/* Stage 2: single IIO owner, monitoring and independent recording. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>
#include <stdint.h>
#include <inttypes.h>
#include <time.h>
#include <math.h>
#define FRAME 56
#define CHUNK (32*FRAME)
#define SOCK "/run/control_monitor.sock"
#define MAX_CLIENTS 4
static volatile sig_atomic_t stop;
static char base[512], dev[128];
static void halt(int sig) { (void)sig; stop=1; }
static int put(const char *path,const char *val) {
    int fd=open(path,O_WRONLY|O_CLOEXEC); if(fd<0) return -1;
    ssize_t n=write(fd,val,strlen(val)); int e=errno; close(fd); errno=e;
    return n==(ssize_t)strlen(val)?0:-1;
}
static int attr(const char *key,const char *val) {
    char p[1024]; snprintf(p,sizeof p,"%s/%s",base,key); return put(p,val);
}
static int find_device(void) {
    glob_t g={0}; int result=-1;
    if(glob("/sys/bus/iio/devices/iio:device*",0,NULL,&g)) return -1;
    for(size_t i=0;i<g.gl_pathc;i++) {
        char p[1024], name[128]; snprintf(p,sizeof p,"%s/name",g.gl_pathv[i]);
        FILE *f=fopen(p,"r"); if(!f) continue;
        char *s=fgets(name,sizeof name,f); fclose(f);
        if(!s) continue;
        name[strcspn(name,"\r\n")]=0;
        if(strcmp(name,"control_stream")) continue;
        snprintf(base,sizeof base,"%s",g.gl_pathv[i]);
        snprintf(dev,sizeof dev,"/dev/%s",strrchr(base,'/')+1); result=0; break;
    }
    globfree(&g); return result;
}
static int configure(void) {
    if(attr("buffer/enable","0")) return -1;
    char p[1024]; glob_t g={0}; snprintf(p,sizeof p,"%s/scan_elements/*_en",base);
    if(glob(p,0,NULL,&g)) return -1;
    int ok=0;
    for(size_t i=0;i<g.gl_pathc;i++) if(put(g.gl_pathv[i],"1")) {ok=-1;break;}
    globfree(&g);
    if(ok || attr("buffer/length","128") || attr("buffer/enable","1")) return -1;
    return 0;
}
/* Recording protocol: UNIX SOCK_SEQPACKET; S/R <hex mask> [rec_avg], Q, A <next index>.
 * First response JSON, then packed frame packets. One active recording session.
 * Monitoring socket and packets remain unchanged from v1. */
#define REC_SOCK "/run/control_record.sock"
#ifndef SPILL_DIR
#define SPILL_DIR "/root/control_spill"
#endif
#define RING_FRAMES 4096
#define PENDING_MAX 8
static const char *names[16]={"AVG0","AVG1","AVG2","AVG3","PHASE0","PHASE1","AO0","AO1","AO2","AO3","AO4","AO5","PID0","PID1","PID2","PID3"};
static const unsigned offsets[16]={0,4,8,12,16,20,24,26,28,30,32,36,40,44,48,52};
static const unsigned widths[16]={4,4,4,4,4,4,2,2,2,2,4,4,4,4,4,4};
#define MAX_REC_AVG 1024u
static unsigned mask, stride, rec_avg=1, avg_count;
static int64_t avg_sum[16];
/* Zynq/Linux IIO and wire representation are little-endian. */
static void reset_avg(void){avg_count=0;memset(avg_sum,0,sizeof avg_sum);}

static uint64_t next_index, ack_index, session, spill_first, spill_count, spill_serial;
static int rec=-1, spill=-1, active=0, failed=0;
static int pending[PENDING_MAX];
static unsigned char ring[RING_FRAMES][FRAME];
static char run_id[80], spill_path[512];
static uint64_t start_ns;
static double sample_rate;
static uint64_t now_ns(void){struct timespec t; clock_gettime(CLOCK_REALTIME,&t);return (uint64_t)t.tv_sec*1000000000ULL+t.tv_nsec;}
static void close_rec(void){if(rec>=0)close(rec);rec=-1;}
static unsigned pack(unsigned char *out,const unsigned char *in){unsigned n=0;for(unsigned i=0;i<16;i++)if(mask&(1u<<i)){memcpy(out+n,in+offsets[i],widths[i]);n+=widths[i];}return n;}
static int write_all(int fd,const void *v,size_t n){const unsigned char *p=v;while(n){ssize_t w=write(fd,p,n);if(w<0&&errno==EINTR)continue;if(w<=0)return -1;p+=w;n-=(size_t)w;}return 0;}
static int send_packet(int fd,const void *p,size_t n){return send(fd,p,n,MSG_DONTWAIT|MSG_NOSIGNAL)==(ssize_t)n?0:-1;}
static int schema(char *out,size_t cap,uint64_t first,uint64_t count,const char *kind){
    char rate[64]="null"; if(sample_rate>0)snprintf(rate,sizeof rate,"%.17g",sample_rate);
    int n=snprintf(out,cap,"{\"schema_version\":2,\"stream_type\":\"control\",\"kind\":\"%s\",\"run_id\":\"%s\",\"session_id\":%" PRIu64 ",\"start_timestamp_ns\":%" PRIu64 ",\"first_sample_index\":%" PRIu64 ",\"num_frames\":%" PRIu64 ",\"frame_bytes\":%u,\"channel_mask\":%u,\"sample_rate_hz\":%s,\"rec_avg\":%u,\"channels\":[",kind,run_id,session,start_ns,first,count,stride,mask,rate,rec_avg);
    if(n<0||(size_t)n>=cap)return -1;
    unsigned off=0;for(unsigned i=0;i<16;i++)if(mask&(1u<<i)){
        const char *dtype=i<6||i>=12?"<i4":i<10?"<u2":"<u4";
        int k=snprintf(out+n,cap-(size_t)n,"%s{\"id\":%u,\"name\":\"%s\",\"dtype\":\"%s\",\"offset\":%u,\"valid_bits\":%u}",off?",":"",i+4,names[i],dtype,off,i==10||i==11?20:widths[i]*8);
        if(k<0||(size_t)k>=cap-(size_t)n)return -1;
        n+=k;off+=widths[i];
    }
    if((size_t)n+3>=cap)return -1;
    memcpy(out+n,"]}\n",4);return n+3;
}
static struct timespec spill_opened;
static int spill_metadata(int initial){
    char path[540],tmp[560],json[4096];
    snprintf(path,sizeof path,"%s%s",spill_path,initial?".start.meta":".meta");
    snprintf(tmp,sizeof tmp,"%s.tmp",path);
    int n=schema(json,sizeof json,spill_first,spill_count,"spill");if(n<0)return -1;
    if(initial){ /* Omit final count rather than claim completion. */
        char *p=strstr(json,"\"num_frames\":0,");if(!p)return -1;
        size_t k=strlen("\"num_frames\":0,");memmove(p,p+k,strlen(p+k)+1);n-=(int)k;
    }
    int fd=open(tmp,O_WRONLY|O_CREAT|O_EXCL|O_CLOEXEC,0600);if(fd<0)return -1;
    int err=write_all(fd,json,(size_t)n)||fsync(fd);if(close(fd))err=1;
    if(err||link(tmp,path)){unlink(tmp);return -1;}unlink(tmp);
    int dfd=open(SPILL_DIR,O_RDONLY|O_DIRECTORY|O_CLOEXEC);if(dfd<0)return -1;
    err=fsync(dfd);close(dfd);return err;
}
static int finish_spill(void){
    if(spill<0)return 0;
    struct stat st;int err=fstat(spill,&st);
    if(!err&&(uint64_t)st.st_size!=spill_count*stride){errno=EIO;err=-1;}
    if(fsync(spill))err=-1;
    if(close(spill))err=-1;
    spill=-1;
    if(!err)err=spill_metadata(0);
    fprintf(stderr,"Control spill closed: %s first=%" PRIu64 " frames=%" PRIu64 "\n",spill_path,spill_first,spill_count);return err;
}
static void rec_error(const char *msg){perror(msg);close_rec();if(finish_spill())perror("finish spill");active=0;failed=1;fprintf(stderr,"CONTROL RECORDING FAILED; monitoring continues\n");}
static int open_spill(uint64_t first){
    int n=snprintf(spill_path,sizeof spill_path,"%s/spill_control_idx_%s_%" PRIu64 "_%016" PRIu64 "_p%06" PRIu64 ".bin",SPILL_DIR,run_id,session,first,spill_serial++);
    if(n<0||(size_t)n>=sizeof spill_path){errno=ENAMETOOLONG;return -1;}
    spill=open(spill_path,O_WRONLY|O_CREAT|O_EXCL|O_CLOEXEC,0600);spill_first=first;spill_count=0;
    if(spill<0)return -1;
    if(spill_metadata(1)){close(spill);spill=-1;return -1;}
    clock_gettime(CLOCK_MONOTONIC,&spill_opened);
    fprintf(stderr,"Control spill opened: %s first=%" PRIu64 "\n",spill_path,first);return 0;
}
static int spill_append(const void *p,size_t frames){
    struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);
    if(spill_count&&(t.tv_sec-spill_opened.tv_sec>60 || (t.tv_sec-spill_opened.tv_sec==60 && t.tv_nsec>=spill_opened.tv_nsec))){
        uint64_t first=spill_first+spill_count;
        if(finish_spill()||open_spill(first))return -1;
    }
    if(write_all(spill,p,frames*stride))return -1;
    spill_count+=frames;return 0;
}
static int switch_spill(void){
    close_rec();if(spill>=0)return 0;
    if(ack_index>next_index||next_index-ack_index>RING_FRAMES){errno=EOVERFLOW;return -1;}
    if(open_spill(ack_index))return -1;
    unsigned char batch[CHUNK];
    for(uint64_t i=ack_index;i<next_index;){size_t n=(size_t)(next_index-i);if(n>32)n=32;
        for(size_t j=0;j<n;j++)memcpy(batch+j*stride,ring[(i+j)%RING_FRAMES],stride);
        if(spill_append(batch,n))return -1;
        i+=n;
    }return 0;
}
static void handle_acks(void){
    if(rec<0)return;
    for(unsigned k=0;k<128;k++){
        char b[128],extra;uint64_t a;ssize_t n=recv(rec,b,sizeof b-1,MSG_DONTWAIT|MSG_TRUNC);
        if(n<0&&(errno==EAGAIN||errno==EWOULDBLOCK))return;
        if(n<0&&errno==EINTR)continue;
        if(n<=0||n>=(ssize_t)sizeof b){if(switch_spill())rec_error("disconnect spill");return;}
        b[n]=0;
        if(sscanf(b,"A %" SCNu64 " %c",&a,&extra)!=1||a<ack_index||a>next_index){if(switch_spill())rec_error("invalid ACK spill");return;}
        ack_index=a;
    }
}
/* Non-overlapping block mean in integer code units, truncating toward zero.
 * The accumulator persists across network disconnects, not recording sessions.
 * PHASE (wrapped BAM) is intentionally unsupported for rec_avg>1. */
static size_t average_pack(unsigned char *packed,const unsigned char *buf,size_t n){
    size_t emitted=0;
    for(size_t k=0;k<n;k++){
        const unsigned char *f=buf+k*FRAME;
        if(rec_avg==1){pack(packed+emitted++*stride,f);continue;}
        for(unsigned i=0;i<16;i++)if(mask&(1u<<i)){
            if(i<6||i>=12){int32_t v;memcpy(&v,f+offsets[i],4);avg_sum[i]+=v;}
            else if(i<10){uint16_t v;memcpy(&v,f+offsets[i],2);avg_sum[i]+=v;}
            else {uint32_t v;memcpy(&v,f+offsets[i],4);avg_sum[i]+=v;}
        }
        if(++avg_count==rec_avg){
            unsigned char *dst=packed+emitted++*stride;
            for(unsigned i=0;i<16;i++)if(mask&(1u<<i)){
                int64_t v=avg_sum[i]/(int64_t)rec_avg;
                if(i<6||i>=12){int32_t x=(int32_t)v;memcpy(dst,&x,4);}
                else if(i<10){uint16_t x=(uint16_t)v;memcpy(dst,&x,2);}
                else {uint32_t x=(uint32_t)v;memcpy(dst,&x,4);}
                dst+=widths[i];
            }
            reset_avg();
        }
    }
    return emitted;
}
static void record_chunk(const unsigned char *buf,size_t usable){
    if(!active)return;
    unsigned char packed[CHUNK];
    handle_acks();if(!active)return;
    size_t n=average_pack(packed,buf,usable/FRAME);
    if(!n)return;
    if(rec>=0&&next_index-ack_index+n>RING_FRAMES){if(switch_spill()){rec_error("ring pressure spill");return;}}
    if(rec<0){if(spill<0&&open_spill(next_index)){rec_error("open spill");return;}if(spill_append(packed,n)){rec_error("write spill");return;}next_index+=n;return;}
    for(size_t i=0;i<n;i++)memcpy(ring[(next_index+i)%RING_FRAMES],packed+i*stride,stride);
    next_index+=n;
    if(send_packet(rec,packed,n*stride)&&switch_spill())rec_error("send spill");
}
static void reply(int c,const char *s){(void)send_packet(c,s,strlen(s));}
static void stop_recording(void){
    if(!active)return;
    handle_acks();if(!active)return;
    if(rec>=0&&ack_index<next_index){if(switch_spill()){rec_error("stop spill");return;}}
    close_rec();if(finish_spill()){rec_error("finish spill");return;}active=0;
    fprintf(stderr,"Control recording stopped: session=%" PRIu64 " frames=%" PRIu64 " discarded_partial_input_frames=%u\n",session,next_index,avg_count);
    reset_avg();
}
static int command(int c,const char *b){
    char op,extra,maskstr[32],avgstr[32],ratestr[64];unsigned m,requested_avg=1;
    if(!strcmp(b,"T")){
        char header[4096],out[4600];int n=active?schema(header,sizeof header,next_index,0,"live"):0;
        if(n>0){header[n-1]=0;snprintf(out,sizeof out,"{\"state\":\"%s\",\"ack_next_index\":%" PRIu64 ",\"session\":%s}",rec>=0?"LIVE":"SPILL",ack_index,header);}
        else snprintf(out,sizeof out,"{\"state\":\"%s\"}",failed?"FAILED":"IDLE");
        reply(c,out);return 0;
    }
    if(!strcmp(b,"Q")){stop_recording();reply(c,failed?"ERROR recording failed":"OK stopped");return 0;}
    int fields=sscanf(b,"%c %31s %31s %63s %c",&op,maskstr,avgstr,ratestr,&extra);
    double requested_rate=0;
    if(fields==4){char *e;requested_rate=strtod(ratestr,&e);if(op!='S'||*e||!isfinite(requested_rate)||requested_rate<=0){reply(c,"ERROR invalid rate");return 0;}fields=3;}
    char *end; unsigned long mv=0,av=1;
    if(fields==2||fields==3){
        errno=0;mv=strtoul(maskstr,&end,16);
        if(errno||*end||!mv||mv>0xffff)fields=0;
        if(fields==3){errno=0;av=strtoul(avgstr,&end,10);if(errno||*end||!av||av>MAX_REC_AVG)fields=0;}
    }
    if((fields!=2&&fields!=3)||(op!='S'&&op!='R')){reply(c,"ERROR expected S/R hexmask [rec_avg 1..1024] or Q");return 0;}
    m=(unsigned)mv;requested_avg=(unsigned)av;
    if(requested_avg>1&&(m&0x30)){reply(c,"ERROR PHASE channels require rec_avg=1");return 0;}
    if(op=='S'){
        if(active){reply(c,"ERROR recording already active; use R or Q");return 0;}
        mask=m;stride=0;for(unsigned i=0;i<16;i++)if(mask&(1u<<i))stride+=widths[i];
        sample_rate=requested_rate;rec_avg=requested_avg;reset_avg();session++;next_index=ack_index=0;start_ns=now_ns();failed=0;
    }else{
        if(!active||rec>=0||m!=mask||requested_avg!=rec_avg){reply(c,"ERROR no matching disconnected recording");return 0;}
        if(finish_spill()){rec_error("reconnect finish spill");reply(c,"ERROR spill finalize");return 0;}
    }
    char header[4096];int n=schema(header,sizeof header,next_index,0,"live");
    if(n<0||send_packet(c,header,(size_t)n)){if(op=='R'&&open_spill(next_index))rec_error("reopen spill");return 0;}
    rec=c;ack_index=next_index;active=1;
    fprintf(stderr,"Control recording %s: session=%" PRIu64 " first=%" PRIu64 " mask=%04x frame_bytes=%u rec_avg=%u\n",op=='S'?"started":"resumed",session,next_index,mask,stride,rec_avg);return 1;
}
static void process_commands(int listener){
    handle_acks();
    for(unsigned k=0;k<PENDING_MAX;k++){
        int c=accept4(listener,NULL,NULL,SOCK_NONBLOCK|SOCK_CLOEXEC);if(c<0)break;
        unsigned i;for(i=0;i<PENDING_MAX;i++)if(pending[i]<0){pending[i]=c;break;}if(i==PENDING_MAX)close(c);
    }
    for(unsigned i=0;i<PENDING_MAX;i++)if(pending[i]>=0){
        char b[128];int c=pending[i];ssize_t n=recv(c,b,sizeof b-1,MSG_DONTWAIT|MSG_TRUNC);
        if(n<0&&(errno==EAGAIN||errno==EWOULDBLOCK||errno==EINTR))continue;
        pending[i]=-1;if(n<=0||n>=(ssize_t)sizeof b){close(c);continue;}b[n]=0;if(!command(c,b))close(c);
    }
}
static int make_rec_listener(void){
    if(mkdir(SPILL_DIR,0700)&&errno!=EEXIST)return -1;
    struct stat st;if(stat(SPILL_DIR,&st)||!S_ISDIR(st.st_mode)){errno=ENOTDIR;return -1;}
    int fd=socket(AF_UNIX,SOCK_SEQPACKET|SOCK_NONBLOCK|SOCK_CLOEXEC,0);if(fd<0)return -1;
    struct sockaddr_un a={.sun_family=AF_UNIX};strcpy(a.sun_path,REC_SOCK);unlink(REC_SOCK);
    if(bind(fd,(struct sockaddr*)&a,sizeof a)||chmod(REC_SOCK,0600)||listen(fd,PENDING_MAX)){close(fd);unlink(REC_SOCK);return -1;}
    for(unsigned i=0;i<PENDING_MAX;i++)pending[i]=-1;
    snprintf(run_id,sizeof run_id,"%" PRIu64 "_%ld",now_ns(),(long)getpid());return fd;
}

int main(void) {
    int lock=open("/run/control_streamd.lock",O_CREAT|O_RDWR|O_CLOEXEC,0600);
    if(lock<0 || flock(lock,LOCK_EX|LOCK_NB)) {perror("control daemon lock");return 1;}
    int fd=-1, ls=-1, rs=-1, configured=0, bound=0, rc=1;
    int clients[MAX_CLIENTS]; for(int i=0;i<MAX_CLIENTS;i++) clients[i]=-1;
    signal(SIGINT,halt); signal(SIGTERM,halt); signal(SIGPIPE,SIG_IGN);
    if(find_device()) {fprintf(stderr,"control_stream not found\n");goto done;}
    configured=1; if(configure()) {perror("configure IIO");goto done;}
    fd=open(dev,O_RDONLY|O_NONBLOCK|O_CLOEXEC); if(fd<0){perror("open IIO");goto done;}
    ls=socket(AF_UNIX,SOCK_SEQPACKET|SOCK_NONBLOCK|SOCK_CLOEXEC,0);
    if(ls<0){perror("socket");goto done;}
    struct sockaddr_un a={.sun_family=AF_UNIX}; strcpy(a.sun_path,SOCK); unlink(SOCK);
    if(bind(ls,(struct sockaddr*)&a,sizeof a)){perror("bind");goto done;}
    bound=1; chmod(SOCK,0600); if(listen(ls,4)){perror("listen");goto done;}
    rs=make_rec_listener(); if(rs<0){perror("record listener");goto done;}
    fprintf(stderr,"control_stream: %s buffer_length=128 read_frames=32 recording_socket=%s\n",dev,REC_SOCK);
    unsigned char buf[CHUNK+FRAME]; size_t carry=0; rc=0;
    while(!stop){
        struct pollfd p[4+PENDING_MAX]={{ls,POLLIN,0},{fd,POLLIN,0},{rs,POLLIN,0},{rec,POLLIN,0}};
        for(unsigned i=0;i<PENDING_MAX;i++)p[4+i]=(struct pollfd){pending[i],POLLIN,0};
        int n=poll(p,4+PENDING_MAX,250); if(n<0){if(errno==EINTR)continue;perror("poll");rc=1;break;}
        if(p[0].revents&POLLIN){
            int c=accept4(ls,NULL,NULL,SOCK_NONBLOCK|SOCK_CLOEXEC);
            if(c>=0){int i; for(i=0;i<MAX_CLIENTS;i++)if(clients[i]<0){clients[i]=c;break;} if(i==MAX_CLIENTS)close(c);}
        }
        process_commands(rs);
        if(p[1].revents&(POLLERR|POLLHUP|POLLNVAL)){fprintf(stderr,"IIO poll error\n");rc=1;break;}
        if(!(p[1].revents&POLLIN))continue;
        ssize_t got=read(fd,buf+carry,CHUNK);
        if(got<0){if(errno==EAGAIN||errno==EINTR)continue;perror("IIO read");rc=1;break;}
        if(!got)continue;
        if(got!=CHUNK)fprintf(stderr,"short_read=%zd expected=%d\n",got,CHUNK);
        size_t total=carry+(size_t)got, usable=total/FRAME*FRAME;
        if(usable){
            record_chunk(buf,usable);
            for(int i=0;i<MAX_CLIENTS;i++)if(clients[i]>=0){
                ssize_t sent=send(clients[i],buf,usable,MSG_DONTWAIT|MSG_NOSIGNAL);
                if(sent<0&&(errno==EAGAIN||errno==EWOULDBLOCK||errno==EINTR))continue;
                if(sent!=(ssize_t)usable){close(clients[i]);clients[i]=-1;}
            }
        }
        carry=total-usable; memmove(buf,buf+usable,carry);
    }
done:
    if(rs>=0){stop_recording();for(unsigned i=0;i<PENDING_MAX;i++)if(pending[i]>=0)close(pending[i]);close(rs);unlink(REC_SOCK);}
    for(int i=0;i<MAX_CLIENTS;i++)if(clients[i]>=0)close(clients[i]);
    if(ls>=0)close(ls);
    if(bound)unlink(SOCK);
    if(fd>=0)close(fd);
    if(configured)attr("buffer/enable","0");
    close(lock); return rc;
}
