# FPGA Bitstream 생성, BOOT 이미지 및 PS/PC 배포 매뉴얼

기준: 2026-12-22 / ZedBoard–AD7768-4 / Vivado 2025.2 / AI Offset RTL / Control 56B / PS Control v5 / ADC v9 / GUI v9.

관련 문서: [시스템 백서](SYSTEM_WHITEPAPER.md) · [UI 운용](UI_USER_MANUAL.md) · [데이터 복구 및 HDF5](SPILL_AND_DATA_CONVERSION.md)

## 1. 환경과 프로젝트 구조

Windows에 AMD Vivado 2025.2가 설치되어 있으며 WSL Ubuntu에서 `cmd.exe`를 통해 Windows Vivado batch를 실행한다. 기존 검증된 ADI HDL 트리를 사용한다. 새로 stock ADI 프로젝트를 생성하는 절차가 아니다.

| 항목 | 경로 |
|---|---|
| Windows Vivado | `C:\AMDesignTools\2025.2\Vivado\bin\vivado.bat` |
| Windows Bootgen | `C:\AMDesignTools\2025.2\Vivado\bin\bootgen.bat` |
| HDL root (WSL) | `/mnt/c/hdl_clean` |
| FPGA project (WSL) | `/mnt/c/hdl_clean/projects/ad7768evb/zed` |
| BOOT 작업 폴더 | `/mnt/c/hdl_clean/boot_test` |
| Git 저장소 | `~/git_work/Zed_ad7768FMCZ-4` |
| PC 프로그램 | `~/git_work/Zed_ad7768FMCZ-4/pc` |
| PS 소스 | `~/git_work/Zed_ad7768FMCZ-4/ps` |
| 보드 연결 | `ssh ad7768` (root, SSH alias) |

프로젝트 구조:

```text
hdl_clean/
  scripts/adi_env.tcl
  library/                         # ADI HDL IP 및 공통 RTL
  projects/
    scripts/                       # ADI project Tcl
    common/zed/                    # ZedBoard 공통 BD 및 XDC
    ad7768evb/
      common/ad7768evb_bd.tcl
      zed/
        system_project.tcl
        system_bd.tcl
        system_top.v
        system_constr.xdc
        app_ctrl.v
        app_ctrl_reg.v
        avg4ch_prog.v
        cordic_atan2.v
        pid_core.v
        input_normalizer.v
        ao_scaler.v
        ao_scaler_20bit.v
        da3_driver.v
        ad5791_driver.v
        control_stream_serializer.v
        run_vivado_2025.tcl
  boot_test/
    fsbl.elf
    u-boot_zynq_zed.elf
    devicetree.dtb
    boot_ai_offset.bif
    system_top_ai_offset.bit
    BOOT_ai_offset.BIN
```

`system_bd.tcl`은 프로젝트 공통 BD를 `source ../common/ad7768evb_bd.tcl`로 참조한다. 현재 사용자 확인에 따라 위 경로에 정상 배치된 상태이다. 정상적인 프로젝트 구성요소로서 전체 HDL 트리 및 수정본을 함께 보존한다. `system_project.tcl`은 ADI 프로젝트 환경 및 보드 Tcl을 로드하고 `adi_project ad7768evb_zed`, `adi_project_files`, `adi_project_run ad7768evb_zed`를 실행한다. Serializer는 `system_bd.tcl`에서 추가된다.

### Git 저장소와 실제 빌드 폴더

Git 저장소와 Vivado 작업 폴더는 별개이다.

| Git 보관 경로 | 실제 작업 및 배포 위치 |
|---|---|
| `fpga/ad7768evb/` | `/mnt/c/hdl_clean/projects/ad7768evb/` |
| `boot/` | 검증된 배포 이미지 보관; Bootgen의 실제 작업 폴더는 `/mnt/c/hdl_clean/boot_test` |
| `driver/IIOdriver/` | IIO 드라이버 소스 및 모듈 |
| `ps/` | ZedBoard `/root/`에 필요한 파일 배포 |
| `pc/` | WSL GUI 및 데이터 처리 실행 |
| `docs/` | 시스템 운용 문서 |

`fpga/ad7768evb/`는 전체 ADI HDL 트리가 아니다. 기존 ADI HDL 환경에서 필요한 프로젝트 소스만 반영한 후 빌드한다. `common/`과 `zed/`의 상대경로를 유지한다. 기존 프로젝트와 배포 파일은 먼저 백업하고, 생성된 Vivado 프로젝트나 캐시는 무조건 덮어쓰지 않는다.
2026-12-22 정리에서는 Git 소스가 실제 작업 소스와 일치하는지 확인했으며 실제 작업 폴더는 변경하지 않았다.

### 1.1 변경 범위 및 소스 관리

12-07 AI Offset 변경은 `app_ctrl.v`, `app_ctrl_reg.v`, `system_top.v`, `system_bd.tcl` 네 파일이다. 현재 56B ABI, CORDIC2 raw 입력, ADC Full Stream 기록, AO 초기 midscale 및 PS/PC 기록 인터페이스는 유지된다. `ai_offset_avg_rtl.zip`은 이 네 파일만 담은 변경 번들이며 전체 프로젝트가 아니다. 나머지 RTL, ADI 라이브러리, 프로젝트 공통 BD, XDC, IP 설정 및 버전은 사용 중인 프로젝트와 함께 보존한다.

수정이 필요한 경우 먼저 Git commit 또는 별도 백업으로 동작 중인 프로젝트 및 기존 BOOT를 보존한다. 정상 동작 중인 프로젝트를 불필요하게 삭제하거나 초기화하지 않는다. 이미 반영된 RTL은 다시 복사할 필요 없다.

## 2. Bitstream 및 XSA 생성

### 2.1 실제 사용한 빌드 명령 (WSL)

```bash
cd /mnt/c/hdl_clean/projects/ad7768evb/zed
printf 'set ::env(ADI_IGNORE_VERSION_CHECK) 1\nsource system_project.tcl\n' > run_vivado_2025.tcl
cmd.exe /C 'cd /d C:\hdl_clean\projects\ad7768evb\zed && C:\AMDesignTools\2025.2\Vivado\bin\vivado.bat -mode batch -source run_vivado_2025.tcl'
```

기존 `run_vivado_2025.tcl`이 동일 내용이면 첫 `printf`는 생략 가능하다. 이 Tcl wrapper는 프로젝트 ADI 버전 검사(요구 2023.2)를 2025.2 환경에서 무시하도록 한다. 이는 실제 빌드 성공한 조합이지 모든 ADI/Vivado 버전의 호환성을 보장하는 것은 아니다. 이 프로젝트의 기준 빌드는 위 Windows batch 명령이다. 별도 `make clean`은 필요하지 않다.

### 2.2 산출물과 Timing 확인 (WSL)

```bash
cd /mnt/c/hdl_clean/projects/ad7768evb/zed
ls -lh ad7768evb_zed.runs/impl_1/system_top.bit \
       ad7768evb_zed.sdk/system_top.xsa
find . -name timing_impl.log -print
```

빌드 종료 로그에서 synthesis/implementation, routing, DRC, bitstream 및 XSA 생성 성공과 최신 수정 시각을 확인한다. `timing_impl.log`의 최종 timing 결과를 확인한다(라우팅 중간 추정값과 구분).

12-07 AI Offset 빌드 실기 결과:

| 항목 | 결과 |
|---|---|
| Setup WNS / TNS | +0.340 ns / 0 ns |
| Setup failing endpoints | 0 / 59190 |
| Hold WHS / THS | +0.014 ns / 0 ns |
| Hold failing endpoints | 0 / 59093 |
| Pulse width WPWS / TPWS | +1.100 ns / 0 ns |
| Pulse width failing endpoints | 0 / 23573 |
| Routing failed nets / DRC errors | 0 / 0 |
| Timing | All user specified timing constraints are met |
| Bitstream | `ad7768evb_zed.runs/impl_1/system_top.bit`, 약 2.1M |
| XSA | `ad7768evb_zed.sdk/system_top.xsa`, 약 991K |

이전 bitstream 약 3.9M와 크기가 다를 수 있다(압축 등 빌드 옵션 차이). 크기만으로 불량 여부를 판단하지 않는다. 타이밍 충족은 실제 모든 기능 검증과 별개이다.

## 3. Bootgen으로 BOOT.BIN 생성

현재 AI Offset 수정은 기존 DT, FSBL, U-Boot와 호환되는 범위에서 배포했다. DMA/주소/클럭 등 플랫폼 인터페이스가 달라지는 향후 변경에는 DT/FSBL 등 갱신 여부를 별도 확인한다.

### 3.1 Bitstream 복사 및 BIF 작성 (WSL)

```bash
cd /mnt/c/hdl_clean/boot_test
# 기존 release와 이름이 겹치면 새 파일명을 사용하거나 먼저 백업한다.
cp -i ../projects/ad7768evb/zed/ad7768evb_zed.runs/impl_1/system_top.bit system_top_ai_offset.bit
cmp ../projects/ad7768evb/zed/ad7768evb_zed.runs/impl_1/system_top.bit system_top_ai_offset.bit
```

`cmp`가 차이 없이 종료해야 한다. 동일 release 이름으로 다시 빌드할 경우 이전 파일을 덮어쓰지 않도록 관리한다. 기존 실기에서는 `cp -n`으로 새 이름에 복사했다. 위 `cmp`는 이번 문서에 추가한 확인 절차이다.

`boot_ai_offset.bif` 내용:

```text
the_ROM_image:
{
[bootloader] ./fsbl.elf
./system_top_ai_offset.bit
./u-boot_zynq_zed.elf
}
```

현재 Git의 `boot/boot_ai_offset.bif`는 검증된 BIF이다. 새 작업 환경에서는 FSBL 및 U-Boot와 함께 Bootgen 작업 폴더에 복사한다. 이전 Stream56 BIF를 필요로 하지 않는다.

BIF 내용 확인:

```bash
cat boot_ai_offset.bif
```

### 3.2 Bootgen (WSL)

```bash
cmd.exe /C 'cd /d C:\hdl_clean\boot_test && C:\AMDesignTools\2025.2\Vivado\bin\bootgen.bat -arch zynq -image boot_ai_offset.bif -o BOOT_ai_offset.BIN'
ls -lh BOOT_ai_offset.BIN
sha256sum BOOT_ai_offset.BIN
```

실기 결과 `[INFO] : Bootimage generated successfully`, BOOT 약 2.7M. 동일 이름이 이미 존재할 때는 별도 release 폴더나 새 출력 이름을 사용한다. FSBL, U-Boot, DTB 및 이전 배포 BOOT는 별도 백업한다. Git 작업 트리에는 현재 검증된 배포 파일을 보관한다.

## 4. SSH를 이용한 SD BOOT 업데이트

SD 카드를 물리적으로 탈착할 필요 없다. 보드 전원은 유지하고 ADC/Control REC를 정상 STOP, GUI 종료, 외부 장비를 안전한 상태로 둔다. BOOT 교체 중 전원을 차단하지 않는다.

### 4.1 전송 (WSL)

```bash
scp /mnt/c/hdl_clean/boot_test/BOOT_ai_offset.BIN ad7768:/root/
ssh ad7768
```

### 4.2 백업 및 BOOT 파일 교체 (ZedBoard root shell)

```bash
lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINT
findmnt -t vfat
ls -lh /root/BOOT_ai_offset.BIN /boot/BOOT.BIN
```

실제 `/dev/mmcblk0p1` 2G vfat가 `/boot`에 rw mount되어 있었다. `/dev/mmcblk0p2`는 root ext4이다. **실제 mount를 확인하고** 올바른 BOOT 위치만 변경한다.

```bash
cp -n /boot/BOOT.BIN /root/BOOT_before_ai_offset.BIN &&
cp /root/BOOT_ai_offset.BIN /boot/BOOT.BIN &&
sync
sha256sum /root/BOOT_ai_offset.BIN /boot/BOOT.BIN
```

위 백업 이름은 12-07 최초 적용 때 사용했다. 이미 백업이 존재하는 유지보수라면 날짜가 다른 새 이름으로 현재 BOOT를 별도 백업한다. 두 해시가 일치하고 백업을 확인한 뒤에만:

```bash
reboot
```

12-07 실제 두 파일의 SHA-256:

```text
e7c090b65131e64f160cd8cee757cb2884c1b44fd11852daaad850851a28150f
```

위 해시는 당시 파일 전용이다. 재빌드한 BOOT는 새로운 해시가 나올 수 있다.

### 4.3 재부팅 확인

WSL에서 `ssh ad7768` 재연결 후 ZedBoard에서:

```bash
for d in /sys/bus/iio/devices/iio:device*; do
    echo "$d: $(cat "$d/name")"
done
systemctl is-active control-iio-stream.service
systemctl is-active control-stream.service
```

실기: device1 `cf_axi_adc`, device2 `xadc`, device3 `control_stream`; 두 서비스 active. IIO 번호가 변경될 수 있으므로 name 확인이 우선이다.

GUI 종료 상태에서 Monitor 확인 (ZedBoard):

```bash
timeout --foreground 5s python3 /root/control_monitor_client_v1.py > /tmp/control_boot_test.bin
python3 -c 'import os; n=os.path.getsize("/tmp/control_boot_test.bin"); print("Bytes:",n,"Frames:",n//56,"Remainder:",n%56)'
```

12-07 새 BOOT + v2 데몬 시험: 4,006,912 B, 71,552 frames, remainder 0. v3 전환 후에도 3,992,576 B, 71,296 frames, remainder 0 확인. 시간 기반 근사 수신량이지 정확한 하드웨어 sample rate는 아니다. IIO에 별도 직접 reader를 붙이지 않는다.

### 4.4 AI Offset 기능 확인 (필요할 때)

PID 제어를 비활성화하고 출력/실험 대상의 안전 상태 및 다른 shadow 설정을 확인한 후 실행한다. APPLY는 AI Offset뿐 아니라 기존 shadow 설정 전체를 commit한다. GUI가 동시에 레지스터를 변경하지 않도록 종료한다. 실험 신호가 안정적일 때 baseline/보정 후 56B stream을 각각 수집한다.

```bash
# ZedBoard: AI0 +100000 count, APPLY
busybox devmem 0x43C10030 32 0x000186A0
busybox devmem 0x43C101C0 32 0x00000001
timeout --foreground 5s python3 /root/control_monitor_client_v1.py > /tmp/control_offset_test.bin
# 시험 완료 후 AI0 zero 복원 및 APPLY
busybox devmem 0x43C10030 32 0x00000000
busybox devmem 0x43C101C0 32 0x00000001
```

baseline은 같은 조건의 `/tmp/control_boot_test.bin`이다. 분석:

```bash
python3 - <<'PY'
import struct

def means(path):
    with open(path, 'rb') as f:
        data = f.read()
    sums = [0]*4
    n = 0
    for frame in struct.iter_unpack('<6i4H2I4i', data):
        for i in range(4):
            sums[i] += frame[i]
        n += 1
    return [s/n for s in sums]
a = means('/tmp/control_boot_test.bin')
b = means('/tmp/control_offset_test.bin')
for i in range(4):
    print(f'AVG{i}: before={a[i]:.2f}, after={b[i]:.2f}, delta={b[i]-a[i]:.2f}')
PY
```

기대 AVG0 변화 약 -100000 count, 나머지는 입력 변동 범위. 실제 -100002.79 확인. AXI register write 성공과 실측 동작을 구분한다. 이 시험을 반복할 필요가 없으면 GUI에서 정상 운용한다.

### 4.5 BOOT rollback

보드가 SSH 접속 가능한 상태라면 정상 기록 종료 후 백업 BOOT를 `/boot/BOOT.BIN`에 복사, `sync`, 해시 일치 확인 후 재부팅한다. 백업 파일의 버전과 ABI를 먼저 확인한다. SSH 자체가 불가능한 경우에는 SD 카드 등 현장 복구 수단이 필요하다. 이전 BOOT는 AI Offset 미지원일 수 있으므로 호환 GUI를 사용한다.

### 4.6 Git에 보관된 검증 배포 파일

2026-12-22 확인한 SHA-256:

| 파일 | SHA-256 |
|---|---|
| `boot/BOOT_ai_offset.BIN` | `e7c090b65131e64f160cd8cee757cb2884c1b44fd11852daaad850851a28150f` |
| `boot/system_top_ai_offset.bit` | `37c0c421abb25ffdd5d7ba8ac540614438d341baa7c6332b2ea313b69773cf00` |
| `boot/system_top.xsa` | `39dd32aac9a043798e3afb623564c31b12a64cff62bbd22605cbd229053e6ec3` |
| `boot/devicetree.dtb` | `a04f32aab7e9df17228b8e9e46012bb3d7948bfa5d6fe94b19a34e5472fddc32` |

BOOT 및 DTB는 실제 보드에 배치된 파일과 일치한다. Bitstream과 XSA는 최신 Vivado 산출물과 일치한다. DTB는 실제 보드에서 회수하였으며 DTS는 해당 DTB의 역변환본이다. 원본 DTS의 주석 및 include 구조는 역변환본에 보존되지 않는다. 역변환 과정에서 node 명명 규칙 관련 경고가 있었으나 기존 검증 DTB는 수정하지 않았다.

새로 빌드하지 않고 현재 검증된 BOOT 이미지를 복원하는 경우에는 WSL에서 `scp ~/git_work/Zed_ad7768FMCZ-4/boot/BOOT_ai_offset.BIN ad7768:/root/`로 전송한 후 4.2절의 백업 및 교체 절차를 따른다.

## 5. PS Control IIO 드라이버

현재 56B용 `.ko` 및 DTB는 이미 설치·검증되어 있다. AI Offset과 Control REC_avg 변경만으로 드라이버 재컴파일할 필요 없다. 새 장비 복원 시에만 기존 검증 절차를 참고한다.

Git 보관 위치: `driver/IIOdriver/`.

`control_iio_stream.c`는 기존 WSL 드라이버 작업 소스와 바이트 단위로 일치한다. 현재 보드에 배치된 `.ko`도 Git에 반영하였다. 2026-12-22 파일 해시 비교 결과이며 모듈 재컴파일 시험은 아니다.

- C 소스 SHA-256: `5c43a1cb691772fd90a20a248dfb55cc9c70081c349580547a1930f329f65a2e`
- 배포 모듈 SHA-256: `abc8921033ee9427b82836c2626a647aaa9428e6afafc838f366583e295d1124`

상세 드라이버 빌드 방법: [Control IIO Stream Driver Build Guide](../driver/IIOdriver/control_iio_stream_driver_build_guide.md)

WSL 모듈 빌드:

```bash
mkdir -p /tmp/control_iio_build
cp ~/git_work/Zed_ad7768FMCZ-4/driver/IIOdriver/{control_iio_stream.c,Makefile} \
   /tmp/control_iio_build/
make -C /home/coolj/linux_adi M=/tmp/control_iio_build \
  ARCH=arm CROSS_COMPILE=arm-linux-gnueabihf- modules
```

보드 커널 `6.1.70-284114-g2e8908932dfd`; ADI kernel source commit `2e8908932dfd`. Makefile `obj-m += control_iio_stream.o`. 검증된 모듈 경로 `/root/control_iio_stream.ko`, unit `/etc/systemd/system/control-iio-stream.service`. 기존 unit의 ExecStart `/sbin/insmod /root/control_iio_stream.ko`, ExecStop `/sbin/rmmod control_iio_stream`. 전체 실제 unit/DTB/커널 소스를 함께 백업한다. 기존 모듈이 정상 작동하는 경우 vermagic 문자열만으로 재설치를 결정하지 않는다.

새 모듈 배포 및 IIO 재설정은 Control daemon과 모든 recording을 중지한 유지보수 단계에서만 진행한다. 기존 모듈·DTB와 호환성 및 되돌릴 수 있는 수단을 확보한다.

## 6. PS Recording Daemon 설치

2026-12-21 Spill 개선 버전이다. FPGA, BOOT, 기존 DMA 및 IIO 드라이버의 변경은 필요 없다.

- ADC: `ad7768_recordd_v9`
- Control: `control_recordd_v5`
- Control record client: `control_record_client_v3.py`
- Control monitor client: `control_monitor_client_v1.py`
- ADC stream client: `ad7768_stream_client_v4`
- 세션 상태 조회: `recording_status.py`

설치 전 ADC 및 Control Recording을 정상 종료하고 필요한 Spill을 회수한다. GUI도 종료한다. 현재 운영 중인 보드에는 v5 및 v9가 이미 설치되어 있으므로 GUI만 교체할 때는 이 설치 절차를 반복할 필요 없다.

### 6.1 소스 전송 (WSL)

```bash
cd ~/git_work/Zed_ad7768FMCZ-4/ps

scp ad7768_recordd_v9.c control_recordd_v5.c \
    control_record_client_v3.py recording_status.py ad7768:/root/

ssh ad7768
```

현재 정상 설치된 기존 monitor client 및 ADC stream client는 재설치할 필요 없다. 대응 소스는 Git의 `ps/`에 보관한다. 신규 보드에는 기존 DMA/IIO 및 서비스 환경, SSH 인증, 두 client가 먼저 준비되어야 한다.

### 6.2 보드에서 컴파일

```bash
cd /root

gcc -O2 -Wall -Wextra -o ad7768_recordd_v9 ad7768_recordd_v9.c
gcc -O2 -Wall -Wextra -o control_recordd_v5 control_recordd_v5.c

ls -lh ad7768_recordd_v9 control_recordd_v5

systemctl cat control-stream.service
```

기존 daemon 실행 파일과 service override를 보존한다. ADC daemon은 GUI에서 필요할 때 실행하므로 별도 systemd 서비스를 추가하지 않는다. 기존 ADC daemon이 활성 기록 중이면 종료하지 않는다. 기록 종료 및 Spill 회수 후 이전 버전이 idle임을 확인하고 종료한다. 두 IIO owner를 동시에 실행하지 않는다.

### 6.3 Control 서비스 전환

기존 시스템의 기본 서비스 unit:

```ini
[Unit]
Description=Control DMA Streaming and Recording Daemon
After=control-iio-stream.service
Requires=control-iio-stream.service

[Service]
Type=simple
User=root
WorkingDirectory=/root
ExecStart=/root/control_recordd_v2
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
```

기존 override가 있는 경우 먼저 별도 백업한다.

```bash
if [ -f /etc/systemd/system/control-stream.service.d/override.conf ]; then
    cp -a /etc/systemd/system/control-stream.service.d/override.conf \
        /root/control-stream.override.$(date +%Y%m%d_%H%M%S).conf
fi
```

기존 override의 내용을 확인하고 다른 설정은 보존한다. 현재 보드와 동일한 ExecStart 전용 override의 경우:

```bash
mkdir -p /etc/systemd/system/control-stream.service.d

cat > /etc/systemd/system/control-stream.service.d/override.conf <<'UNIT'
[Service]
ExecStart=
ExecStart=/root/control_recordd_v5
UNIT

systemctl daemon-reload
systemctl restart control-stream.service
systemctl status control-stream.service --no-pager -l
```

실제 실행 프로세스 및 기록 상태 확인:

```bash
ps -eo pid,args | grep -E '[a]d7768_recordd|[c]ontrol_recordd'

python3 /root/recording_status.py control T
python3 /root/recording_status.py adc T
```

현재 검증된 정상 대기 상태의 예:

```json
{"state": "IDLE", "daemon_running": true}
{"state": "IDLE", "daemon_running": false}
```

ADC daemon은 기록을 시작하지 않았다면 실행 중이지 않아도 정상이다. 새 장비에서 기존 unit이 disabled이면 설치 및 확인 후 필요에 따라 `systemctl enable control-stream.service`를 수행한다. 기존 보드는 enabled였다.

### 6.4 PS rollback

기록을 정상 종료하고 기존 Spill을 회수한 뒤 서비스 전환 이전에 백업한 override와 대응 실행 파일을 복원한다. 이전 운영 버전은 `control_recordd_v3`과 `control_record_client_v2.py`였다. 롤백 시 PS daemon과 호환되는 이전 GUI 및 Receiver를 함께 사용한다. 단순히 override를 삭제하면 원래 unit의 v2가 적용될 수 있으므로 이전 운영 버전의 override를 명시적으로 복원한다.

```bash
# 실제 백업 파일 이름을 확인한 후 사용
cp /root/control-stream.override.v3.conf \
    /etc/systemd/system/control-stream.service.d/override.conf
systemctl daemon-reload
systemctl restart control-stream.service
systemctl status control-stream.service --no-pager -l
```

## 7. PC 설치 및 실험 시작

최신 PC 프로그램과 UI는 `pc/`에 함께 배치한다.

```bash
cd ~/git_work/Zed_ad7768FMCZ-4/pc
source /mnt/c/Users/coolj/jpark/.pidvenv/bin/activate
python PIDctrl_recording_control_v9.py
```

최신 Recording 도구: ADC Receiver v14, Control Receiver v4, ADC/Control Spill Fetch v4, ADC Reconstruction v6, Control Reconstruction v4, HDF5 Converter v4. 공통 모듈 `recording_index_common.py`와 `recording_recovery.py`를 같은 폴더에 유지한다.

Main AVG 기본 64, AI Vref 4 V, Control REC_avg 기본 1, AI Offset 기본 0 V, AO 환산 범위 0~5 V. UI 기본값을 실제 PL 설정으로 자동 간주하지 않는다. 새 기록 전 필요한 설정을 Apply한다. 기존 세션 Resume 시에는 기존 설정과 기록 조건을 유지하고 다시 Apply하지 않는다.

저장 경로는 WSL 절대 경로를 사용한다. 예: `/mnt/c/Users/coolj/jpark/recordings`.

자세한 설치, 상태 확인, Resume 및 자동 경로 복구 방법은 [PC Recording README](../pc/README.md)를 참조한다.

## 8. 변경에 따른 빌드 필요 여부

| 변경 | 필요한 작업 |
|---|---|
| PL RTL/BD/XDC/AI Offset 연산 | FPGA bit/XSA → BOOT → 배포, 필요한 경우 DT/드라이버 검토 |
| GUI AI Offset 입력값 / Main AVG / PID/AO 설정 | GUI Apply, FPGA 재빌드 없음 |
| Control REC_avg 값 | GUI 선택 후 REC Start, PS 재빌드 없음 |
| Control Recorder C 소스 | PS gcc / service 전환, FPGA 재빌드 없음 |
| GUI/UI/수신기/복구/변환 코드 | 해당 PC 파일 교체, 필요 시 대응 PS protocol 버전 확인 |
| DMA/IIO ABI / DT 변경 | PL·DT·드라이버·PS·PC 전체 호환성 검토 |

## 9. 릴리스 보존 및 검증 경계

보존 권장: 전체 수정 HDL 트리 및 ADI commit, `run_vivado_2025.tcl`, XDC/BD/RTL, 최종 timing log, `.bit`/`.xsa`, BIF/FSBL/U-Boot/DTB/BOOT와 SHA-256, DT 및 커널 소스/모듈, PS 데몬 소스 및 binary, actual systemd unit + drop-in, 현재 PC 프로그램 전체와 Python package 버전. 실제 IP/SSH private key/실험 데이터는 Git에서 분리한다.

2026-12-21 Control v5 서비스 적용 및 기록 시험을 완료했다. 실제 네트워크 단절, Spill 분할, 재연결, 중복 제거, 종료 메타 누락 복구 및 HDF5 변환을 확인하였다. Session 3 및 5의 복원 결과는 각각 63,332 및 27,752 프레임이며 내부 gap은 0이다. 독립적으로 확보한 최종 보드 인덱스가 없으므로 세션 끝부분 유실 여부는 확정하지 않는다.

ADC v9는 컴파일 완료하였으나 최신 ADC Spill 실기 시험은 생략하였다. GUI v9의 기존 저장 경로 자동 입력은 실제 보드 환경에서 추가 확인이 필요하다.

2026-12-22 Git 저장소의 FPGA 소스, 배포 이미지, IIO 모듈 및 관련 경로를 사용자 확인 결과에 맞추어 정리하였다. 이 정리 과정에서 현재 운용 중인 보드와 Vivado 작업 폴더는 변경하지 않았다. 기존 ADI HDL 트리 및 kernel 환경 전체의 재현 빌드는 별도 검증 범위이다.

전체 시스템 구성은 [최상위 README](../README.md)를 참조한다.
