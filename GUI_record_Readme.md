# AD7768 / ZedBoard 기록 및 Spill 복원 패키지

**Release: 2026-12-21 — GUI v9 / Control daemon v5 / ADC daemon v9**

이 패키지는 AD7768 EVB + ZedBoard 시스템의 PC(WSL) 기록, PS Spill, 세션 재개, 데이터 복원 및 HDF5 변환 기능을 개선한 버전이다. 기존 FPGA 비트스트림, BOOT.BIN, DMA, IIO, ADC 평균 및 PID 연산, ACK 패킷 구조는 변경하지 않는다. 이 패키지를 적용하기 위해 FPGA 재빌드나 보드 재부팅이 필요하지 않다.

- 작업 디렉터리(WSL): `/home/coolj/spill_upgrade_v2`
- Windows 배포 디렉터리: `C:\upgrade\spill_upgrade_v2`
- 보드 SSH 별칭: `ad7768`
- Python 환경: `/mnt/c/Users/coolj/jpark/.pidvenv`

## 1. 파일 및 버전

모든 PC Python 스크립트와 UI 파일은 같은 디렉터리에 둔다.

| 파일 | 역할 |
|---|---|
| `PIDctrl_recording_control_v9.py` | 최신 GUI. 상태 조회, Resume, 모니터링 자동 재연결, 저장 경로 자동 복구 |
| `PIDctrl_ai_offset_rec_avg.ui` | GUI Qt Designer UI |
| `ad7768_receiver_v14.py` | PC ADC 기록 Receiver |
| `control_receiver_v4.py` | PC Control 기록 Receiver |
| `ad7768_recordd_v9.c` | PS ADC 기록/Spill daemon 소스 |
| `control_recordd_v5.c` | PS Control 모니터링/기록/Spill daemon 소스 |
| `control_record_client_v3.py` | PS Control 기록 SSH 브리지 |
| `recording_status.py` | PS ADC/Control 상태 조회 및 원격 Stop |
| `ad7768_spill_fetch_v4.py` | ADC Spill 회수 |
| `control_spill_fetch_v4.py` | Control Spill 회수 |
| `ad7768_reconstruct_v6.py` | ADC 인덱스 기반 복원 |
| `control_reconstruct_v4.py` | Control 인덱스 기반 복원 |
| `recording_index_common.py` | 세션 및 구간 메타, 파일명, 무결성 검사 공통 모듈 |
| `recording_recovery.py` | Spill 회수·복원 공통 모듈 |
| `recordings_to_hdf5_v4.py` | ADC/Control HDF5 변환 |
| `README.md` | 본 배포 및 사용 문서 |

별도로 설치되어 있는 보드의 `/root/ad7768_stream_client_v4`, `/root/control_monitor_client_v1.py`, `control-iio-stream.service`는 기존 시스템의 구성 요소이며 그대로 사용한다. 신규 보드를 처음부터 구성하는 전체 시스템 패키지는 아니다.

## 2. 기록 구조

실시간 GUI 모니터링과 ADC/Control 기록은 서로 독립된 연결로 동작한다. 기록 데이터는 정상 연결 중 PC에 저장하고, PS는 연결 단절 또는 미확인 데이터 보존이 필요한 경우에만 Spill 파일에 저장한다. 정상 녹화 Stop 과정에서 아직 ACK되지 않은 마지막 프레임을 보존하기 위해 작은 Spill 파일이 생성될 수도 있다.

PC와 PS는 각자 파일을 연 시점의 monotonic time을 기준으로 약 60초마다 다음 쓰기 시점에 분할한다. PC와 PS의 분할 시점은 동기화하지 않으며, 파일당 프레임 수는 고정하지 않는다. PS 첫 Spill 파일에는 연결 단절 이전 미확인 데이터가 포함될 수 있다. 분할 시 세션, 인덱스, 평균 상태, ACK 또는 링 버퍼를 초기화하지 않는다.

### 2.1 파일명 및 인덱스

| 종류 | 파일명 |
|---|---|
| ADC PC | `record_idx_<run>_<session>_<first>.bin` |
| ADC PS | `spill_idx_<run>_<session>_<first>.bin` |
| Control PC | `control_idx_<run>_<session>_<first>.bin` |
| Control PS | `spill_control_idx_<run>_<session>_<first>_p<serial>.bin` |

`first`는 파일의 첫 번째 저장 프레임 인덱스이며 평균 적용 후의 출력 프레임 단위이다. Control은 세션 시작 시 0부터, ADC는 기존 daemon-wide 평균 출력 인덱스를 유지한다. Control Spill의 `p<serial>`은 파일 구분용 번호이며 복원 순서를 결정하는 인덱스가 아니다.

### 2.2 시작·종료 메타

- `<data>.start.meta`: 구간 파일을 열 때 첫 payload 전에 생성. run/session, 시작 인덱스, 프레임 크기, 채널 및 평균 등의 정보 포함. 최종 num_frames는 포함하지 않는다.
- `<data>.meta`: 정상적인 구간 종료 시 생성. 최종 num_frames 포함.
- 시작 메타는 갱신하지 않는다. 주기적 메타 쓰기 없음.
- 메타는 임시 파일 및 fsync를 사용해 게시하고, 지원되는 파일시스템에서는 디렉터리도 fsync한다. 데이터 파일은 기존 파일을 덮어쓰지 않는다.
- PC 비정상 종료 시 종료 메타가 없어도 시작 메타, 시작 인덱스, 실제 완전한 프레임 수로 복원할 수 있다. 불완전한 끝 바이트는 복원 결과에서만 제외하며 원본은 수정하지 않는다.

ADC는 4채널 AI0~AI3, signed int32(유효 24bit), 16 bytes/frame의 고정 형식과 텍스트 메타를 사용한다. Control은 채널 마스크로 선택된 복합 프레임과 schema version 2 JSON 메타를 사용한다.

### 2.3 평균 및 샘플레이트

현재 설계의 256 kHz ADC 입력률 가정에 따른 명목 저장 레이트:

- ADC: `256000 / ADC REC AVG`
- Control: `256000 / Main AVG / Control REC AVG`

예: Main AVG=64, Control REC AVG=32이면 125 Hz.

Control은 GUI에서 마지막으로 성공한 Apply에 기록된 Main AVG를 기준으로 계산한다. GUI를 새로 실행한 직후 Apply하지 않았거나 Apply 실패로 값이 불확실하면 `sample_rate_hz`는 null로 유지한다. 이는 실제 데이터 유실이 아니며, HDF5 변환 시에도 임의의 시간축을 만들지 않는다. 새 기록 전에 필요한 제어 설정을 확인하고 Apply한다. 이미 동작 중인 세션을 Resume할 때는 Apply하지 않는다. PL 레지스터의 실제 readback 및 샘플 클럭 실측은 수행하지 않았다.

## 3. GUI 기능

### 3.1 상태 및 기록 재개

상단에 모니터링 상태, ADC/Control 상태, 각 Resume, Check Status 버튼을 표시한다.

- `IDLE`: 새 기록 가능
- `LIVE`: 해당 스트림에서 PC Receiver가 연결된 상태
- `SPILL`: PS에서 기존 세션을 보존 중. Resume 또는 Stop 가능
- `UNKNOWN` / `FAILED`: 연결 또는 기록 상태 확인 필요

GUI 시작, Check Status, 기록 작업 및 Receiver 연결/종료 이벤트에서 상태를 조회한다. 새로운 주기적 보드 상태 조회는 없다. 상태 SSH 조회는 최대 약 8초까지 GUI를 대기시킬 수 있다. 활성 세션을 인식하면 Apply/Reset 및 해당 기록 조건 변경을 제한한다. Resume은 보드의 기존 run ID, session ID, 채널 마스크 및 REC AVG를 사용하며 새로운 실험 settings JSON을 생성하지 않는다. 로컬 Receiver가 없어도 확인 대화상자를 통해 원격 Stop할 수 있다.

Control은 기존 S/R/Q/A 프로토콜과 읽기 전용 T 상태 조회, 선택적 S 명목 레이트 정보를 사용한다. ADC는 기존 바이너리 handshake, ACK 및 연결 시 S 동작을 유지하며 T 및 Stop 확인을 추가했다.

### 3.2 v8: 실시간 모니터링 자동 재연결

기존 GUI는 모니터 SSH가 끊어지면 종료된 연결을 다시 열지 않았으나, v8부터 백그라운드 worker가 자동으로 재연결한다.

- `Monitor: CONNECTING`, `LIVE`, `RECONNECTING`, `STOPPED`
- SSH 연결 timeout 5초, keepalive 3초/2회, 완전한 데이터 프레임 미수신 timeout 12초, 재시도 간격 2초
- 연결마다 partial frame 및 대기 buffer를 분리하여 다른 연결의 바이트가 섞이지 않도록 한다.
- 재연결 후 이전 위상 표시 이력을 초기화한다. 이 동작은 GUI 표시용이며 기록 파일에는 영향을 주지 않는다.

### 3.3 v9: 기존 기록 폴더 자동 복구

PC의 사용자별 경로 기록 위치:

```text
~/.local/state/ad7768/recording_paths/
├── adc.json
└── control.json
```

각 스트림의 최근 기록 경로를 녹화 시작 전에 저장한다. GUI가 보드의 활성 세션을 발견하면 해당 폴더의 동일 run/session 시작 또는 종료 메타와 세션·포맷 정보를 확인해 원래 경로를 자동 입력한다. Resume을 누르면 기존 폴더에서 계속 기록한다. 경로 확인은 해당 로컬 폴더의 메타만 사용하며 전체 바이너리 파일이나 전체 디스크를 스캔하지 않는다.

이전 v8 이하 버전에서 시작한 세션, 경로 기록이 없거나 손상된 경우, 폴더 이동/삭제, 첫 구간 메타 생성 전에 종료된 경우에는 원래 폴더를 수동 선택한다. 일치하는 메타가 없다면 명시적인 확인 없이는 Resume하지 않는다. 경로 기록은 PC 로컬 정보이며 PS에 보내지 않고, 주기 갱신하지 않는다. 이 캐시는 배포 ZIP에 포함하지 않는다.

### 3.4 멀티 GUI 접속

Control daemon의 모니터링 연결 한도는 4개(MAX_CLIENTS=4). ADC 기록과 Control 기록은 각각 한 활성 세션만 허용한다. 모니터링과 기록은 동시에 가능하다. 여러 PC/GUI는 동일한 PL 제어 레지스터를 공유하므로 한 GUI만 제어하고 다른 GUI는 모니터링용으로 사용하는 것을 권장한다. 동시 Apply/Stop 권한의 독점 제어나 GUI 간 상태 트랜잭션은 구현하지 않았다. 동시 다중 제어 및 4개 연결 부하 테스트는 별도로 수행하지 않았다.

## 4. 설치 및 실행

**설치·교체 전 기존 ADC/Control 기록을 정상 종료하고 필요한 Spill을 회수한다.** 이미 실행 중인 구버전 ADC daemon이 있다면 활성 세션과 데이터를 확인하지 않고 종료하지 않는다. 구버전 ADC daemon은 새 T 상태 명령에 응답하지 않을 수 있으므로 기존 도구로 상태를 먼저 확인한다. 기존 ADC daemon이 idle임을 확인하고 필요한 데이터를 회수한 후 종료하여 신규 GUI가 v9 daemon을 시작하도록 한다. 두 IIO 소유자를 동시에 실행하지 않는다.

### 4.1 PS 설치 (새 보드 또는 구버전에서 교체할 때만)

WSL:

```bash
cd ~/spill_upgrade_v2
scp ad7768_recordd_v9.c control_recordd_v5.c \
    control_record_client_v3.py recording_status.py ad7768:/root/
ssh ad7768
```

ZedBoard:

```bash
cd /root
gcc -O2 -Wall -Wextra -o ad7768_recordd_v9 ad7768_recordd_v9.c
gcc -O2 -Wall -Wextra -o control_recordd_v5 control_recordd_v5.c
systemctl cat control-stream.service
```

기존 override 파일을 백업한 후 `systemctl edit control-stream.service`에서 다음과 같이 설정한다.

```ini
[Service]
ExecStart=
ExecStart=/root/control_recordd_v5
```

```bash
systemctl daemon-reload
systemctl restart control-stream.service
systemctl status control-stream.service --no-pager -l
python3 /root/recording_status.py control T
python3 /root/recording_status.py adc T
```

정상 대기 상태의 예:

```json
{"state": "IDLE", "daemon_running": true}
{"state": "IDLE", "daemon_running": false}
```

ADC daemon은 GUI에서 필요할 때 실행하므로 신규 systemd service로 등록하지 않는다. Control v5와 ADC v9가 이미 설치된 현재 보드에서 GUI v9만 교체할 때는 위 PS 설치, 서비스 재시작, 보드 재부팅이 모두 불필요하다.

### 4.2 PC 실행 (WSL)

패키지 전체를 WSL 작업 폴더에 두고, 기존 Python 환경을 사용한다. 모니터링과 상태 조회를 위한 SSH 키 인증 및 `ad7768` 별칭이 준비되어 있어야 한다. PySide6, pyqtgraph, numpy 및 HDF5 변환용 h5py가 필요하다.

```bash
cd ~/spill_upgrade_v2
source /mnt/c/Users/coolj/jpark/.pidvenv/bin/activate
python PIDctrl_recording_control_v9.py
```

정상 종료 및 되돌리기(rollback)는 기록이 정지된 상태에서만 수행한다. Control daemon rollback은 설치 전의 service override 백업을 복구하고 이전 Receiver/GUI와 함께 사용하는 방식이다. GUI v9 → v8 변경에는 보드 프로그램을 되돌릴 필요가 없다.

## 5. Spill 회수, 복원 및 HDF5 변환

먼저 기록을 정상 종료하고 보드 상태를 확인한다. 회수 도구는 지정된 세션의 Spill 파일 이름과 메타/크기를 확인하고 해당 파일만 PC 기록 폴더의 `spill/`에 복사한다. 다른 세션의 기록 payload 또는 전체 PC 데이터 파일을 읽지 않는다. 해당 Spill이 없으면 Matched=0이다. 기존 원격 파일은 삭제하지 않는다. 동일 세션을 다시 회수하면 해당 파일을 다시 전송하여 기존 파일과 비교할 수 있다. 회수 전후 원격 파일 크기/mtime 및 메타를 비교하고 변경을 감지하면 오류를 발생시킨다. 이 검사가 세션 종료를 보장하는 것은 아니므로 회수 전 사용자가 녹화 종료 상태를 확인해야 한다.

Control 예시(WSL; RUN, SID, DIR, SETTINGS는 실제 값으로 변경):

```bash
cd ~/spill_upgrade_v2
source /mnt/c/Users/coolj/jpark/.pidvenv/bin/activate

ssh ad7768 'python3 /root/recording_status.py control T'

DIR=/path/to/control_recording
RUN=1797839679328870370_21732
SID=5
SETTINGS="$DIR/control_settings_20261221T082700_883305Z_c51fd182.json"

python control_spill_fetch_v4.py "$DIR" --run-id "$RUN" --session-id "$SID"

python control_reconstruct_v4.py "$DIR" --run-id "$RUN" --session-id "$SID" \
    --strict -o "$DIR/reconstructed_session${SID}.bin"

python recordings_to_hdf5_v4.py --control "$DIR/reconstructed_session${SID}.bin" \
    --control-settings "$SETTINGS" -o "$DIR/reconstructed_session${SID}.h5"
```

복원은 시작 인덱스와 프레임 수를 기준으로 정렬, 중복 제거 및 유실 검사를 수행한다. 복원 구간에 gap이 있으면 출력 파일을 만들지 않는다. 겹친 구간은 자동으로 값 비교하지 않고 인덱스에 따라 제거한다. 완전한 프레임만 포함하며 원본을 변경하지 않는다. 기존 출력 파일 또는 메타가 존재하면 새 출력 이름을 사용한다. `--verify-only`는 통합 파일 생성 없이 인덱스 및 메타/크기 검사를 수행한다. `--expected-end`는 독립적으로 확보한 보드 최종 exclusive index와 대조할 때 사용한다. 이를 제공하지 않으면 마지막 구간 이후의 유실은 배제할 수 없다. ADC는 첫 관측 인덱스 이전 구간에 대해서도 독립 확인이 필요하다.

ADC 복원에는 `ad7768_spill_fetch_v4.py`, `ad7768_reconstruct_v6.py`를 사용하고 HDF5 변환에는 `--adc` 및 `--adc-settings`를 사용한다. 하나의 HDF5에 ADC와 Control 데이터를 모두 넣을 수 있으며 각 실험 settings JSON은 명시적으로 일치시킨다. 종료 메타 없는 최신 포맷은 시작 메타 및 실제 완전 프레임 수로 복원 가능하다. 이전 포맷의 Spill 시작 인덱스 및 메타가 모두 사라졌다면 별도 수동 복원이 필요할 수 있다.

## 6. 실제 검증 이력 (2026-12-21)

| 검증 | 결과 |
|---|---|
| ZedBoard에서 Control daemon v5 / ADC daemon v9 컴파일 | 성공 |
| Control service v5 적용, IIO/SSH 상태 조회 | 성공 |
| Control 시작·종료 메타 생성, 명목 rate 250 Hz 기록 | 성공 |
| Session 2 PC 약 60초 파일 분할 | 16,273프레임 연속, 크기/인덱스 일치 |
| Session 3 실제 LAN 단절, PS Spill 분할, 자동 재연결 | 성공, PS Spill 4개 회수 |
| Session 3 인덱스 복원 | 63,332프레임, gap=0, 4프레임 overlap 제거. 중복 48 bytes의 원본 값도 직접 비교하여 동일 확인 |
| Session 3 HDF5 변환 | 성공. Apply가 없었던 세션이라 sample_rate_hz=null 유지 |
| GUI v8 모니터링 네트워크 단절 후 자동 재연결 | 실제 작동 확인 |
| Session 5 WSL GUI/Receiver 및 SSH 강제 종료, PS Spill 유지 및 GUI 재개 | 성공, 기존 ID 및 125 Hz 보존 |
| Session 5 종료 메타 없는 PC 파일 복원 | 27,752프레임, gap=0, overlap=0 |
| GUI v9 경로 자동 복구 | 모의 파일·세션 및 UI 분기 테스트 성공; 실제 GUI/보드에서 자동 경로 입력 검증은 아직 남음 |
| ADC 실제 녹화/Spill/Resume | 별도 실환경 검증은 수행하지 않기로 합의 |

Session 3 확인된 구간은 [0, 63332), Session 5 확인된 구간은 [0, 27752)이다. 구간 내부의 유실은 없으나 독립적으로 확정된 보드 최종 인덱스가 없어 끝부분 유실까지 증명한 것은 아니다. Session 5는 WSL 프로세스 강제 종료 실험이며 실제 Windows 업데이트/reboot 시험은 아니다. 장시간 부하, 저장 장치 고장, 물리적 디스크 기록 내구성은 보장하지 않는다. 기존 ACK 의미와 링 버퍼 구조는 그대로 유지했다.

v9 추가 검증: 새 Control 녹화에서 경로 기록 생성 → GUI/Receiver 강제 종료 → 보드 SPILL 확인 → GUI 재실행 → 기존 폴더 자동 입력 확인 → Resume → 정상 Stop → 필요 시 인덱스 복원.

## 7. 배포 파일 정리

현재 버전 구성표의 모든 파일을 보존한다. 이전 GUI v7/v8, Python cache, Windows Zone.Identifier, 검증용 녹화 폴더 및 사용자별 경로 기록은 배포 파일에 필요하지 않다. 실험 데이터와 필요한 백업은 프로젝트 배포 폴더 외부에 보관한다.

정리 후 WSL에서 ZIP 생성 예시:

```bash
cd ~
python3 -m zipfile -c \
    "/mnt/c/upgrade/spill_upgrade_v9_$(date +%Y%m%d_%H%M%S).zip" \
    spill_upgrade_v2
```

생성된 ZIP을 배포 또는 업로드한다. 기존 PS 소스코드, PC Receiver, 공통 모듈, 복원 및 HDF5 변환 도구는 제거하지 않는다.
