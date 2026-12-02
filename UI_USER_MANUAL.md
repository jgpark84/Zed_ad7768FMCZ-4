# ZedBoard–AD7768-4 UI 및 데이터 수집 운용 매뉴얼

기준: 2026-12-02 / `PIDctrl_recording_control_v1.py` / `PIDctrl.ui` / Control Recorder v2.

관련 문서: [시스템 기술 백서](SYSTEM_WHITEPAPER.md) · [Spill 및 데이터 변환 매뉴얼](SPILL_AND_DATA_CONVERSION.md)

## 1. 목적과 운용 원칙

이 UI는 FPGA 제어 설정, I/Q·Phase 및 AO 실시간 모니터링, ADC 4채널 기록, Control 선택 채널 기록을 하나의 프로그램에서 수행한다. ADC REC와 Control REC는 별도 버튼이며 서로 독립적으로 시작/종료할 수 있다. Control REC가 시작되더라도 추가 IIO 모니터 스트림을 열지는 않는다. 상시 데몬이 동일한 56B DMA 데이터를 모니터 및 기록 경로로 분배한다.

> 실험 안전: AO 설정은 실제 연결 장비의 허용 범위를 확인하고 적용한다. UI의 AO min/max는 물리 단위 환산 범위이지 별도의 안전 인터록이 아니다. PID 초기 이득이나 출력 허용값은 실험 대상에 따라 달라지므로 임의의 권장 수치를 적용하지 않는다.

## 2. 최초 설치 및 실행 환경

### 2.1 PC 필수 파일

아래 9개를 동일 프로젝트의 PC 폴더에 보관한다. 적어도 GUI, UI, 두 receiver는 반드시 같은 디렉터리에 둔다.

| 파일 | 용도 |
|---|---|
| `PIDctrl_recording_control_v1.py` | 최신 GUI/제어/기록 실행 |
| `PIDctrl.ui` | Qt Designer 레이아웃 |
| `ad7768_receiver_v11.py` | ADC PC 기록 |
| `control_receiver_v1.py` | Control PC 기록 |
| `ad7768_spill_fetch_v1.py` | ADC Spill 회수 |
| `ad7768_reconstruct_v3.py` | ADC 복구 |
| `control_spill_fetch_v1.py` | Control Spill 회수 |
| `control_reconstruct_v1.py` | Control 복구 |
| `recordings_to_hdf5_v1.py` | HDF5 통합 |

기존 `PIDctrl_recording.py`는 이전 버전이다. 신규 Control 기록을 이용하려면 반드시 최신 파일로 실행한다.

### 2.2 WSL Ubuntu 및 Python 환경

Windows PowerShell:

```powershell
wsl -d Ubuntu
```

WSL Ubuntu에서 (현 검증 경로):

```bash
cd /home/coolj
source /mnt/c/Users/coolj/jpark/.pidvenv/bin/activate
python -c 'import numpy, PySide6, pyqtgraph, h5py; print("Python packages OK")'
```

새 PC에서 가상환경이 없으면 다음처럼 생성할 수 있다. 아래는 신규 설치 예시이며 기존 환경을 덮어쓸 필요는 없다.

```bash
python3 -m venv ~/.pidvenv
source ~/.pidvenv/bin/activate
python -m pip install numpy PySide6 pyqtgraph h5py
```

OpenSSH 및 WSL의 GUI 표시 환경(WSLg 등)이 필요하다. 정확한 패키지 버전은 검증된 환경에서 `python -m pip freeze`로 확보한다.

### 2.3 SSH 설정 및 보드 확인

`~/.ssh/config`에 아래 형태의 별칭을 설정한다. 실제 IP는 현장 주소로 대체한다.

```sshconfig
Host ad7768
    HostName <BOARD_IP>
    User root
    Port 2022
    IdentityFile ~/.ssh/id_ed25519
```

공개키가 없을 때만 `ssh-keygen -t ed25519`로 생성한다. 기존 개인키를 덮어쓰지 말고, 필요 시 `ssh-copy-id -p 2022 root@<BOARD_IP>`로 공개키를 등록한다. SSH 키 및 실제 IP는 Git에 올리지 않는다.

```bash
ssh -o BatchMode=yes ad7768 'echo SSH_OK'
ssh ad7768 'systemctl is-active control-iio-stream.service control-stream.service'
ssh ad7768 'systemctl cat control-stream.service'
ssh ad7768 'ls -l /root/ad7768_recordd_v6 /root/ad7768_stream_client_v4 /root/control_recordd_v2 /root/control_monitor_client_v1.py /root/control_record_client_v1.py'
ssh ad7768 'df -h /root'
```

기대: SSH_OK, 두 서비스 active, `ExecStart=/root/control_recordd_v2`, 보드 의존 파일 존재, 충분한 보드 저장 공간. ADC 데몬은 GUI ADC REC Start 시 실행되므로 유휴 상태에서 별도 상시 실행할 필요가 없다.

### 2.4 UI 실행

```bash
cd /home/coolj
source /mnt/c/Users/coolj/jpark/.pidvenv/bin/activate
python PIDctrl_recording_control_v1.py
```

창 또는 글씨가 너무 작으면 실행 전 배율 지정:

```bash
QT_SCALE_FACTOR=3 python PIDctrl_recording_control_v1.py
```

3은 실제 사용자 환경에서 필요하다고 판단한 배율 예시다. 화면 크기에 맞춰 조정한다. UI 자체를 변경하려면 `pyside6-designer PIDctrl.ui` 실행 후 MainWindow의 font/geometry 및 layout을 조정한다. Object Name은 바꾸지 않는다. Qt Designer에서 Ctrl+R로 미리보기 가능하다.

## 3. 제어·모니터링 UI 사용법

실제 UI 배치와 글꼴은 `.ui` 파일 수정에 따라 달라질 수 있으므로 아래는 기능 및 Object Name 기준이다.

### 3.1 입력 및 CORDIC 설정

| UI 항목 (Object Name) | 의미 / 사용법 |
|---|---|
| 평균 선택 (`comboBox`) | FPGA 평균 설정 1~1024 avg (2의 거듭제곱), ADC 기록 평균과 별개 |
| CORDIC (`Cordicsel`) | 0(avg), 1(avg), 2(raw) 선택 |
| I channel (`Ichansel`) | ADC0~3 중 I 입력 선택 |
| Q channel (`Qchansel`) | ADC0~3 중 Q 입력 선택 |
| AI Vref (`AIVrev` 또는 `AIVref`) | ADC count의 표시용 양의 full-scale 전압; FPGA 설정을 변경하지 않음 |

- CORDIC0/1을 사용할 때 I/Q 그래프와 Phase 모니터링이 제공된다. CORDIC2는 설정할 수 있지만 현 56B 스트림에 raw I/Q 및 PHASE2가 없으므로 그래프 지원이 제한된다.
- I/Q 그래프는 `counts / 2**23 * Vref` 환산을 사용한다. 실제 ADC의 물리 환산 조건과 맞는 Vref를 사용한다.
- 콤보 변경 즉시 GUI 표시 기준이 바뀔 수 있으므로 FPGA 설정과 일치시키려면 Apply를 수행한다.

### 3.2 PID 설정

| UI 항목 | 의미 |
|---|---|
| `PIDinsel` | 현재 UI 입력 선택 Phase0/1/2 또는 OFF |
| `Setpoint` | PID0 Phase 기준값, rad, -π~π |
| `PIDKp`, `PIDKi`, `PIDKd` | PID0 이득 (실수 입력 → Q16.16) |
| `PIDON` | GUI의 enable 토글; 일반 설정은 Apply 시 전달 |
| `PIDreset` | 현재 GUI enable 상태와 함께 PID0 reset 명령 전송, 별도 Apply 불필요 |
| `apply` | 평균, CORDIC, PID0 및 선택 AO 설정을 쓰고 APPLY 레지스터에 commit |

현재 기록 기능은 PID0~3의 내부 출력 모두를 저장할 수 있지만, UI의 PID 이득/Setpoint 설정은 PID0 중심이다. PID1~3의 완전한 개별 파라미터 설정 UI는 이 버전에 없다. PID 제어 일반이 Phase에 한정되는 것은 아니지만, 현재 GUI setpoint는 phase용 rad/BAM 표현이다.

### 3.3 AO 설정

| UI 항목 | 의미 |
|---|---|
| `AOsel` | AO0(JAU), AO1(JAD), AO2(JBU), AO3(JBD), AO4(JC), AO5(JD) |
| `AO_source` | Manual 또는 PID0~3 선택 |
| `PIDoutmin`, `PIDoutmax` | 선택 AO의 물리적 full-scale min/max (보통 V) |
| `AOmanual` | Manual 모드의 절대 출력 목표값 |
| `AOoffset` | PID 모드에서 PID 출력 0에 대응하는 물리적 center/offset |
| `AOgain` | 현 GUI에서 비활성; 해상도/모드에 따른 자동 gain |
| `PIDOdis`, `PIDoutdis` | 선택 AO의 환산 물리값 및 DAC code 표시 |

Manual 설정 순서: 실제 AO 범위 확인 → AO 선택 → min/max 입력(min < max) → Manual 선택 및 목표값 입력 → 필요 PID 상태 확인 → Apply → AO OUT 확인. PID 모드는 실제 제어 대상의 부호/이득/안정 조건을 먼저 확인한 후 설정한다. AO0~3는 16bit, AO4~5는 20bit이다. 여러 AO를 설정할 때 현재 GUI가 PID0 한계값도 함께 갱신함을 고려한다.

### 3.4 그래프와 기타 표시

- IQ Graph: 최근 GUI refresh 이후 도착한 AVG 기반 I/Q 값들을 표시한다.
- Phase Chart: CORDIC0/1의 BAM32 값을 rad로 변환하고 최근 최대 10,000 sample history를 표시한다. x축은 시간(초)이 아니라 sample 순서이다.
- Phase Error: 선택 phase와 Setpoint의 wrapped 차이 표시. 설정된 PID input과 GUI 표시 CORDIC이 서로 다를 수 있다.
- Load RMS: 최근 보유 phase history의 평균 기준 표준편차를 표시한다. 기록 전체의 RMS나 실제 FPGA loop bandwidth는 아니다.
- GUI dt (ms): Qt 화면 갱신 간격, 목표 33ms. FPGA PID loop time이 아니다.
- 모니터링이 끊겨도 Recorder가 별도로 동작할 수 있다. GUI 모니터는 무손실 기록 소스가 아니다.

## 4. 실험 데이터 수집 절차

### 4.1 기록 전 준비

- 보드 전원/네트워크, 실제 AO 범위, Control 서비스, PC/보드 디스크 여유를 확인한다.
- 실험별 폴더를 새로 생성하고 ADC와 Control 하위 폴더를 나눠 두는 것을 권장한다. 필수 조건은 아니지만 세션 추적이 쉬워진다.
- PL sample rate, FPGA 평균 설정, ADC REC_avg, AO 보정 범위, CORDIC/PID 설정, 실험 ID, 시작/종료 시각을 실험 노트에 기록한다. 현 GUI는 모든 제어 설정을 기록 메타데이터에 자동 저장하지 않는다.

WSL 예시:

```bash
BASE=/mnt/c/Users/coolj/jpark/recordings/experiment_001
mkdir -p "$BASE/adc" "$BASE/control"
```

### 4.2 ADC Recording (기존 경로)

| 설정 | 입력 |
|---|---|
| `REC_avg` | 1, 2, 4, 8, ... 1024 avg 중 선택 |
| `REC_path` | PC 저장 디렉터리(파일명이 아님) |
| `pushButton` | REC Start / REC Stop |

1. `REC_avg` 설정. 예: 검증 시험에서는 64 avg 사용.
2. `REC_path`에 `/mnt/c/Users/coolj/jpark/recordings/experiment_001/adc` 입력.
3. ADC REC Start 클릭. GUI가 보드 ADC recorder와 PC receiver를 시작한다. REC Starting... 이후 정상 실행 상태를 확인한다.
4. 실험 진행. ADC는 AI0~AI3 네 채널 전체를 고정 순서로 기록한다. `.ui`의 `Reccol1`~`Reccol4` 콤보는 현재 기록 채널 선택 기능에 연결되어 있지 않다.
5. ADC REC Stop 클릭 후 종료 상태 확인. `.bin` 및 `.bin.meta`가 생성된다.

ADC 기록은 16B/frame, 4 × int32이며 `REC_avg`는 PS 측 기록 평균이다. 기존 기록에서 시작 index가 0이 아닐 수 있다.

### 4.3 Control Recording (신규 경로)

| UI 설정 | 입력 |
|---|---|
| `REC_AVG0`~`REC_AVG3` | AVG0~3 선택 |
| `REC_AO0`~`REC_AO5` | AO0~5 선택 |
| `REC_PID0`~`REC_PID3` | PID0~3 선택 |
| `Control_REC_path` | Control 저장 디렉터리 |
| `Control_REC` | Control REC Start / Stop |

1. 기록할 채널을 체크한다. 최소 한 채널이 필요하다. PHASE0/1은 GUI 기록 선택에 없다.
2. `Control_REC_path`에 `/mnt/c/Users/coolj/jpark/recordings/experiment_001/control` 입력.
3. Control REC Start 클릭. `Control REC Stop` 표시만으로 연결 성공을 판단하지 말고 status/terminal의 `Connected:` 또는 `Control recording connected`를 확인한다.
4. 기록 중에는 채널과 저장 경로를 변경할 수 없다. 다른 구성을 원하면 Stop 후 다시 선택한다.
5. Control REC Stop 클릭. `Control recording stopped (board confirmed)` 또는 terminal의 `Board: OK stopped` 확인.

선택별 예시:

| 구성 | 예상 mask | Frame bytes |
|---|---|---:|
| AVG0, AO0, AO4 | `0441` | 10 |
| AVG/AO/PID 14개 모두 | `FFCF` | 48 |

Control에는 ADC `REC_avg`가 적용되지 않는다. PL이 전달한 Control frame마다 선택 채널을 저장한다. GUI 모니터는 항상 전체 56B를 사용한다.

### 4.4 동시 Recording

1. ADC 및 Control 경로/평균/채널을 각각 설정한다.
2. ADC REC Start, Control REC Start를 각각 누른다. 필요 시 반대 순서로 진행해도 된다.
3. 두 녹화 상태를 확인한 뒤 실험을 진행한다.
4. 실험 종료 시 두 버튼을 각각 Stop 한다. 한 쪽만 Stop하면 다른 기록은 계속될 수 있다.
5. 기록 파일을 확인하고 실험별 ADC run/session과 Control run/session을 노트에 남긴다.

두 버튼의 시작 시각이 같지 않으며 데이터 rate도 독립적이다. 같은 실험 폴더에 있다는 이유만으로 frame 단위 동기화된 데이터로 해석하지 않는다.

## 5. 정상 종료와 파일 점검

기록 중 GUI 강제 종료, PC 전원 차단, 보드 전원 차단은 피한다. 반드시 두 Recorder를 Stop하고 PC receiver/보드 확인 메시지를 확인한 후 GUI를 닫는다. STOP 과정에서도 tail Spill이 생성될 수 있으므로 **네트워크 장애가 없었더라도 분석 전 Spill 회수/확인**을 권장한다.

```bash
BASE=/mnt/c/Users/coolj/jpark/recordings/experiment_001
ls -lh "$BASE/adc" "$BASE/control"
# finalized metadata 확인
cat "$BASE"/adc/record_*.bin.meta
cat "$BASE"/control/control_*.bin.meta
ssh ad7768 'ls -lh /root/control_spill; df -h /root'
```

최종화된 `.bin.meta`와 `.bin`을 쌍으로 보존한다. 파일 크기가 `num_frames * frame_bytes`인지 확인한다. 아직 기록 중인 segment는 `.meta`가 생성되지 않았을 수 있다. 메타데이터가 없는 파일을 임의로 완성된 세그먼트로 간주하지 않는다.

이후 [복구 및 HDF5 변환 매뉴얼](SPILL_AND_DATA_CONVERSION.md)에 따라 후처리한다.

## 6. 네트워크 장애 시 운용

- 보드 전원을 유지한다. 네트워크 단절 중에는 REC Stop이나 새 Start를 누르지 않는다.
- 네트워크 복구 후 SSH 연결과 receiver 상태를 확인한다. Recorder는 연결 실패가 감지되면 동일 세션 재접속을 시도한다.
- **GUI 모니터와 Recorder는 별개이다.** 현 GUI의 SSHControlStream은 자동 재접속 루프가 없으므로 모니터 SSH가 종료되면 그래프가 자동 회복되지 않을 수 있다. 이때 녹화를 강제 종료하지 말고 먼저 두 receiver 및 보드 상태를 확인한다. 정상 Stop을 완료한 뒤 GUI를 다시 열 수 있다.
- 보드 STOP이 확인되지 않았다면 네트워크를 복구한 뒤 자신이 시작한 세션에 한해 명시적 STOP을 요청한다.

Control STOP 재시도 (WSL, 본인 세션 확인 후):

```bash
cd /home/coolj
python3 control_receiver_v1.py --stop-only
```

ADC STOP 재시도 (본인 ADC 세션 확인 후):

```bash
ssh ad7768 '/root/ad7768_stream_client_v4 --stop'
```

다른 운용자가 사용하는 세션은 정지시키지 않는다. 복구 전 새 REC Start는 기존 ADC 데몬을 정리할 수 있으므로 주의한다. Spill 파일을 확인하고 회수한 뒤 분석한다.

## 7. 진단 가이드

| 증상 | 확인 및 조치 |
|---|---|
| `Could not resolve hostname ad7768` | WSL `~/.ssh/config`와 alias 확인 |
| SSH password prompt / permission denied | 공개키 등록 및 `BatchMode=yes` 검사 |
| UI load 실패 / 위젯 AttributeError | 최신 GUI와 UI 쌍 사용, Object Name 유지 |
| 그래프 없음 | CORDIC0/1 선택, monitor SSH, `control-stream.service` 및 IIO 확인 |
| CORDIC2에서 phase 없음 | 현재 ABI에 phase2/raw I/Q가 없는 정상적인 제한 |
| Control no channels | 최소 1개 체크 |
| Control REC start 실패 / 기존 세션 존재 | terminal 로그 확인, 이전 세션을 확인하고 STOP/Spill 회수 |
| ADC REC 시작 실패 | `/root/ad7768_recordd.log`, device1/name, socket 및 board 바이너리 확인 |
| Stop이 오래 걸리거나 board stop 미확인 | 네트워크 확인, 위 STOP 재시도. 데이터 보존 전 데몬 강제 재시작 금지 |
| 파일이 없거나 예상보다 작음 | 정확한 저장 경로/세션, 최종화, Spill, 메타데이터 확인 |
| AO Apply 실패 | min < max, 실제 범위 및 SSH 상태 확인 |

읽기 전용 진단 명령 (WSL):

```bash
ssh ad7768 'systemctl status control-stream.service --no-pager'
ssh ad7768 'journalctl -u control-stream.service -n 60 --no-pager'
ssh ad7768 'tail -n 60 /root/ad7768_recordd.log'
ssh ad7768 'for d in /sys/bus/iio/devices/iio:device*; do echo "$d $(cat "$d/name")"; done'
ssh ad7768 'ls -l /run/control_monitor.sock /run/control_record.sock /run/ad7768_stream.sock 2>/dev/null; df -h /root'
```

ADC socket은 ADC가 유휴 상태일 때 없을 수 있다. 상시 Control 데몬 동작 중 `/dev/iio:device3`에 별도 직접 읽기 프로그램을 실행하거나 sysfs buffer를 변경하지 않는다.

## 8. Qt Designer 관리용 Object Name

| 종류 | Object Name |
|---|---|
| QPushButton | `pushButton`, `Control_REC`, `apply`, `PIDON`, `PIDreset`, `LoadRms` |
| QPlainTextEdit | `REC_path`, `Control_REC_path` |
| QComboBox | `REC_avg`, `comboBox`, `Cordicsel`, `Ichansel`, `Qchansel`, `AOsel`, `AO_source`, `PIDinsel`, `AOgain` |
| QCheckBox | `REC_AVG0`~`REC_AVG3`, `REC_AO0`~`REC_AO5`, `REC_PID0`~`REC_PID3` |
| QFrame | `IQgraph`, `Phasechart` |

UI 화면 배치는 자유롭게 변경할 수 있으나 Object Name, 콤보 항목 순서 및 widget type은 Python 코드의 계약이다. 변경 후 단독 ADC, 단독 Control, 동시 기록, Apply와 Stop 테스트를 수행한다.

## 9. 실험 운용 체크리스트

- [ ] SSH/서비스/디스크 정상, 실험 대상 안전 범위 확인
- [ ] 실험 폴더 생성 및 실험 ID/PL 설정 기록
- [ ] 실제 AO/AI 보정 설정 확인, 필요한 Apply 완료
- [ ] ADC 평균/경로 및 Control 채널/경로 확인
- [ ] 필요한 두 Recorder 시작 및 연결 확인
- [ ] 실험 후 두 Recorder 정상 Stop 및 board 확인
- [ ] Live와 Spill 원본 보존 및 run/session 기록
- [ ] Strict 복구, HDF5 변환 및 원본 데이터 비교

이 문서는 최신 GUI Python과 2026-11-25 업로드된 최종 Object Name UI, 2026-12-02 사용자 실기 출력에 근거한다. 최신 글꼴/배치 조정 후 UI 파일 자체는 직접 확인하지 않았으므로 화면 위치 대신 Object Name 기준으로 설명했다.
