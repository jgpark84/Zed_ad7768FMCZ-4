# FPGA Bitstream 생성, BOOT 이미지 및 PS/PC 배포 매뉴얼

기준: 2026-12-08 / ZedBoard–AD7768-4 / Vivado 2025.2 / AI Offset RTL / Control 56B / PS Control v3.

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
| PC 프로그램 | `/home/coolj` |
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

기존 BIF에서 생성하는 실제 방식:

```bash
sed 's/system_top_stream56.bit/system_top_ai_offset.bit/' boot_stream56.bif > boot_ai_offset.bif
cat boot_ai_offset.bif
```

### 3.2 Bootgen (WSL)

```bash
cmd.exe /C 'cd /d C:\hdl_clean\boot_test && C:\AMDesignTools\2025.2\Vivado\bin\bootgen.bat -arch zynq -image boot_ai_offset.bif -o BOOT_ai_offset.BIN'
ls -lh BOOT_ai_offset.BIN
sha256sum BOOT_ai_offset.BIN
```

실기 결과 `[INFO] : Bootimage generated successfully`, BOOT 약 2.7M. 동일 이름이 이미 존재할 때는 별도 release 폴더나 새 출력 이름을 사용한다. 기존 `fsbl.elf`, `u-boot_zynq_zed.elf`, DTB 및 `BOOT_stream56.BIN`은 보존한다.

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

## 5. PS Control IIO 드라이버

현재 56B용 `.ko` 및 DTB는 이미 설치·검증되어 있다. AI Offset과 Control REC_avg 변경만으로 드라이버 재컴파일할 필요 없다. 새 장비 복원 시에만 기존 검증 절차를 참고한다.

WSL 모듈 빌드:

```bash
mkdir -p /tmp/control_iio_build
cp /mnt/c/hdl_clean/ao_iio_driver/control_iio_stream.c \
   /mnt/c/hdl_clean/ao_iio_driver/Makefile /tmp/control_iio_build/
make -C /home/coolj/linux_adi M=/tmp/control_iio_build \
  ARCH=arm CROSS_COMPILE=arm-linux-gnueabihf- modules
```

보드 커널 `6.1.70-284114-g2e8908932dfd`; ADI kernel source commit `2e8908932dfd`. Makefile `obj-m += control_iio_stream.o`. 검증된 모듈 경로 `/root/control_iio_stream.ko`, unit `/etc/systemd/system/control-iio-stream.service`. 기존 unit의 ExecStart `/sbin/insmod /root/control_iio_stream.ko`, ExecStop `/sbin/rmmod control_iio_stream`. 전체 실제 unit/DTB/커널 소스를 함께 백업한다. 기존 모듈이 정상 작동하는 경우 vermagic 문자열만으로 재설치를 결정하지 않는다.

새 모듈 배포 및 IIO 재설정은 Control daemon과 모든 recording을 중지한 유지보수 단계에서만 진행한다. 기존 모듈·DTB와 호환성 및 되돌릴 수 있는 수단을 확보한다.

## 6. PS Control Recorder v3 설치 (FPGA 빌드와 독립)

12-07 실제 적용한 방법. ADC Recorder v6와 stream client v4 및 IIO driver는 변경하지 않는다. `control_recording_avg_upgrade.zip`을 WSL `/home/coolj`에서 풀어 놓고 기록과 GUI를 종료한다.

WSL:

```bash
cd /home/coolj
unzip -n control_recording_avg_upgrade.zip
scp control_recordd_v3.c control_record_client_v2.py ad7768:/root/
ssh ad7768
```

ZedBoard:

```bash
systemctl cat control-stream.service
cd /root
gcc -O2 -Wall -Wextra -o control_recordd_v3 control_recordd_v3.c
ls -lh /root/control_recordd_v2 /root/control_recordd_v3
```

컴파일 성공 후 기존 v2 binary와 unit을 보존한다. 실제 original unit:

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

v3 override 설치 (ZedBoard, 현재와 같은 구성 기준):

```bash
mkdir -p /etc/systemd/system/control-stream.service.d
cat > /etc/systemd/system/control-stream.service.d/override.conf <<'UNIT'
[Service]
ExecStart=
ExecStart=/root/control_recordd_v3
UNIT
systemctl daemon-reload
systemctl restart control-stream.service
systemctl status control-stream.service --no-pager
pgrep -af control_recordd
```

새 장비에서 unit이 등록되어 있지만 disabled 상태이면 `systemctl enable control-stream.service`를 수행한다. 실제 기존 보드는 enabled였다. `active (running)` 및 `/root/control_recordd_v3`를 확인한다. 4.3의 monitor 검증을 반복한 다음 GUI를 실행한다. v3 실제 부팅 후 자동 실행 재시험은 없지만 unit/override는 영구 파일로 등록되었다.

### 6.1 PS rollback

기록/GUI 종료 후 해당 v3 override가 위 두 ExecStart 줄만 포함한 파일인지 확인하고 별도 이름으로 보존하여 비활성화한다. 다른 설정을 포함한 override는 임의 제거하지 않는다.

```bash
mv /etc/systemd/system/control-stream.service.d/override.conf \
   /root/control-stream-v3-override.conf.bak
systemctl daemon-reload
systemctl restart control-stream.service
systemctl status control-stream.service --no-pager
```

v2 원본 unit이 다시 적용된다. v2용 record client/receiver와 GUI를 함께 사용한다(예: AI Offset BOOT와 GUI v4, 기존 Control v1 도구). v5 receiver v2는 v3 rec_avg metadata가 필요하다. ADC 경로는 별개이다.

## 7. PC 설치 및 실험 시작

최신 9개 PC 파일 목록은 [UI 매뉴얼](UI_USER_MANUAL.md) 2.1 참조. GUI와 UI 및 두 receiver를 같은 디렉터리에 둔다. ADC v11 receiver와 v1 fetch/v3 reconstruct 유지, Control v2 tools 및 converter v3 사용.

```bash
cd /home/coolj
source /mnt/c/Users/coolj/jpark/.pidvenv/bin/activate
python PIDctrl_recording_control_v5.py
```

Main AVG 기본 64, AI Vref 4 V, Offset 입력 0 V, Control REC_avg 기본 1, AO 환산 0~5 V. UI 기본값을 실제 PL 설정으로 자동 간주하지 않고 필요한 Apply를 먼저 수행한다. 실험 경로는 `/home/coolj/recordings/...` 또는 `/mnt/c/Users/coolj/jpark/recordings/...` 등 WSL 절대 경로 사용. 자세한 조작은 UI 매뉴얼 참조.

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

보존 권장: 전체 수정 HDL 트리 및 ADI commit, `run_vivado_2025.tcl`, XDC/BD/RTL, 최종 timing log, `.bit`/`.xsa`, BIF/FSBL/U-Boot/DTB/BOOT와 SHA-256, DT 및 커널 소스/모듈, PS 데몬 소스 및 binary, actual systemd unit + drop-in, PC 9개 파일과 Python package 버전. 실제 IP/SSH private key/실험 데이터는 Git에서 분리한다.

이 매뉴얼은 기존 문서, 제공된 AI Offset RTL/BD와 PS/PC upgrade ZIP, 실제 12-07 사용자 터미널 출력 및 12-08 정상 프로젝트 배치 확인을 기반으로 작성했다. 전체 ADI HDL 트리, FSBL/U-Boot/DTB 원본, 현재 사용자 PC/보드 파일을 이 작성 환경에서 직접 열거나 빌드하지는 않았다. 최신 v3의 실제 동시 기록(사용자 요청으로 생략), Spill 복구 및 HDF5 변환은 아직 재시험하지 않았다. 현재 동작 중인 시스템을 문서 작성 과정에서 변경하지 않았다.
