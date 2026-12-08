# ZedBoard–AD7768-4 계측 및 FPGA 제어 시스템 기술 백서

- 기준 버전: **2026-12-08 문서 기준 (12-07 실기 검증 / AI Offset / Control Stream 56B / Control Recorder v3)**
- 대상: 개발자, 실험 운용자, 데이터 분석자, 시스템 유지보수 담당자
- 관련 문서: [FPGA 및 PS 빌드·배포](BUILD_AND_DEPLOY.md), [UI 운용 매뉴얼](UI_USER_MANUAL.md), [Spill 복구 및 HDF5 변환 매뉴얼](SPILL_AND_DATA_CONVERSION.md)
- 범위: PL/PS/PC 인터페이스, 레지스터 제어, 데이터 수집 및 저장, 장애 대응, 검증과 재현. 전체 FPGA RTL 설계 및 회로 사양은 별도 PL 프로젝트에 해당한다.

## 1. 개요 및 설계 목적

이 시스템은 ZedBoard(Zynq PL+PS)와 AD7768-4 기반의 실시간 제어·계측 플랫폼이다. FPGA에서 신호 처리 및 PID 연산을 수행하고, PS Linux가 DMA 데이터를 수집하며, PC의 Python/Qt 프로그램에서 실시간 모니터링, 레지스터 설정 및 장기 데이터 기록을 수행한다. 네트워크 연결의 일시적인 단절 시 기록 데이터를 보드 로컬 저장소에 보존(Spill)하고, 복구 이후 PC에 회수하여 샘플 순서대로 재구성한다.

핵심 설계 원칙:

1. ADC 기록 경로와 Control 기록 경로의 독립성: DMA, IIO, Recorder, 샘플 인덱스 및 데이터 저장 주기를 서로 분리한다.
2. Control DMA 단일 소유자: GUI 모니터링과 기록이 같은 IIO 장치를 각자 열지 않고 상시 데몬에서 분기한다.
3. 모니터링과 데이터 기록의 의미 분리: GUI는 표시용 최신 데이터 소비자이며 기록의 무결성을 GUI 버퍼에 의존하지 않는다.
4. 장애 복구: ACK, 제한된 Ring Buffer 및 보드 저장소를 결합한다. 네트워크 장애 동안 보드 전원·DMA·저장소가 정상이라는 전제가 필요하다.
5. 원본 보존: Live 및 Spill 바이너리와 메타데이터를 유지하고 후처리 결과를 별도 생성한다. HDF5에서는 스트림 간 강제 재샘플링을 하지 않는다.

## 2. 전체 아키텍처

```mermaid
flowchart LR
  subgraph PL[Zynq PL]
    AI[AD7768-4 입력 경로] --> ADC[ADC 기록 DMA]
    AI --> AVG[Main AVG]
    AVG --> OFF[AI0~3 Offset 차감]
    OFF --> DSP[CORDIC0/1 / PID / AO 처리]
    AI --> RAW[CORDIC2 raw I/Q]
    RAW --> DSP
    OFF --> CTL[Control DMA 56B]
    DSP --> CTL
    DSP --> DAC[AO 출력 경로]
  end
  subgraph PS[ZedBoard Linux PS]
    ADC --> IIO1[cf_axi_adc]
    IIO1 --> AR[ad7768_recordd_v6 / REC_avg]
    CTL --> IIO3[control_stream]
    IIO3 --> CR[control_recordd_v3]
    AR --> AS[ADC Spill]
    CR --> CA[Control REC_avg]
    CA --> CS[Control Spill]
    CR --> MC[monitor client]
    AR --> AC[ADC stream client]
    CA --> CC[Control record client]
  end
  subgraph PC[PC / WSL Ubuntu]
    MC --> GUI[Qt GUI]
    GUI --> REG[SSH devmem / Apply]
    AC --> A[ADC receiver]
    CC --> C[Control receiver]
    A --> AL[ADC Live]
    C --> CL[Control Live]
    AS -. SSH 회수 .-> AF[ADC 복구]
    CS -. SSH 회수 .-> CF[Control 복구]
    AL --> AF
    CL --> CF
    AF --> H[HDF5 ADC 그룹]
    CF --> J[HDF5 Control 그룹]
    GUI --> SJ[세션 설정 JSON]
    SJ --> HS[HDF5 Settings 그룹]
  end
  REG --> DSP
  REG --> AVG
  REG --> OFF
```

위 그림은 논리적 데이터 흐름이다. ADC Recording은 Main AVG 및 AI Offset을 통과하지 않는 독립 Full Stream 경로로 운용한다(사용자 확인). ADC DMA의 세부 전처리/실제 입력 주기 및 공통 BD 전체는 별도 원본을 기준으로 확인한다. Control AVG는 보정 후 값이며 CORDIC2의 raw I/Q는 보정 대상이 아니다.

### 2.1 인터페이스 및 장치

| 구분 | ADC 기록 | Control 스트림/기록 |
|---|---|---|
| AXI-DMAC 주소 | `0x7c480000` | `0x7c400000` |
| IIO name | `cf_axi_adc` | `control_stream` |
| 실기 장치 번호 | `/dev/iio:device1` | `/dev/iio:device3` |
| 입력 Scan | 4 × `le:s24/32>>0` = 16B | 16 논리 채널, 56B |
| 저장 Frame | 4 × int32 = 16B | 채널 선택에 따른 가변 크기 |
| PS 프로세스 | `ad7768_recordd_v6` | `control_recordd_v3` |
| IIO 설정 | 기본 4096 scans, 4096 scans 읽기 | 128 scans, 32 scans 요청(1792B) |
| PC 수신 | `ad7768_receiver_v11.py` | `control_receiver_v2.py` |
| 기록 평균 | `REC_avg` (PS) | `Control_REC_avg` (PS, 기본 1) |
| Spill 위치 | `/root/spill_*.bin` | `/root/control_spill/spill_control_*.bin` |

IIO 번호는 등록 순서에 의존한다. Control 데몬은 name으로 검색하지만 ADC v6는 device1 경로를 고정 사용하고 name을 검증한다. 번호 변경 시 ADC 경로 확인이 필요하다. 제3 DMA `0x43000000`도 이전 열거 결과에 있었으나 이 백서의 두 기록 경로와 동일시하지 않는다.

## 3. FPGA 데이터 ABI

### 3.1 Control 56B 전체 프레임

Little endian, 패딩 없는 아래 순서. Control mask는 **로컬 비트 번호**이며 전역 채널 ID 및 FPGA 제어 레지스터의 비트와 구별한다.

| 채널 | 전체 Offset(B) | 형식 | 유효 비트 | Mask bit | 전역 ID |
|---|---:|---|---:|---:|---:|
| AVG0 | 0 | `<i4` | 32 | 0 | 4 |
| AVG1 | 4 | `<i4` | 32 | 1 | 5 |
| AVG2 | 8 | `<i4` | 32 | 2 | 6 |
| AVG3 | 12 | `<i4` | 32 | 3 | 7 |
| PHASE0 | 16 | `<i4` | 32 | 4 | 8 |
| PHASE1 | 20 | `<i4` | 32 | 5 | 9 |
| AO0 | 24 | `<u2` | 16 | 6 | 10 |
| AO1 | 26 | `<u2` | 16 | 7 | 11 |
| AO2 | 28 | `<u2` | 16 | 8 | 12 |
| AO3 | 30 | `<u2` | 16 | 9 | 13 |
| AO4 | 32 | `<u4` | 20 | 10 | 14 |
| AO5 | 36 | `<u4` | 20 | 11 | 15 |
| PID0 | 40 | `<i4` | 32 | 12 | 16 |
| PID1 | 44 | `<i4` | 32 | 13 | 17 |
| PID2 | 48 | `<i4` | 32 | 14 | 18 |
| PID3 | 52 | `<i4` | 32 | 15 | 19 |

Python 전체 프레임 해석: `struct.unpack_from('<6i4H2I4i', raw, offset)`. 기존 32B ABI는 AVG0–3, PHASE0–1, AO0–3까지였고, 56B ABI는 AO4–5 및 PID0–3를 추가한다. 32B용 GUI/드라이버와 혼용 금지.

- PHASE는 signed32 BAM(Binary Angle Measurement)이다. `phase_rad = phase_code * 2*pi / 2**32`.
- AO0–3는 16-bit DAC 코드, AO4–5는 20-bit DAC 코드(저장 슬롯 32-bit)이다. AO 코드는 실제 아날로그 출력의 독립적인 전압 측정값이 아니다.
- GUI의 Control 녹화는 PHASE0/1을 제외한 14개를 선택하도록 구성되어 있다. 데몬 및 CLI는 PHASE를 포함한 16개도 지원하지만 `rec_avg=1`에서만 허용된다.
- CORDIC0/1은 평균화 I/Q, CORDIC2는 raw I/Q 경로로 설정 가능하다. 현 Control DMA에는 PHASE2 및 CORDIC2의 raw I/Q가 없다.

### 3.2 Control 선택 기록 ABI

선택 mask의 비트 순서대로 해당 필드를 복사하며 중간 패딩을 추가하지 않는다. 선택하지 않은 필드는 기록에서 제외되지만 모니터링 56B 프레임에는 변화가 없다.

| 선택 | Mask | Frame |
|---|---:|---:|
| AVG0, AO0, AO4 | `0x0441` (1089) | 10B |
| GUI 14개 전체 | `0xFFCF` (65487) | 48B |
| CLI 16개 전체 | `0xFFFF` (65535) | 56B |

예를 들어 `0x0441`은 AVG0 offset 0, AO0 offset 4, AO4 offset 6이다. GUI 전체 선택에서는 AVG0–3 offset 0/4/8/12, AO0–3 offset 16/18/20/22, AO4–5 offset 24/28, PID0–3 offset 32/36/40/44이다. 분석 프로그램은 선택 메타데이터의 `dtype`, `offset`, `frame_bytes`를 사용해야 한다.

### 3.3 ADC 기록 ABI 및 평균화

ADC 입력 scan은 4채널 signed24를 32-bit 슬롯으로 전달한다. v6 소스는 signed24 값을 해석한 뒤 채널별 int64 누적 및 정수 나눗셈(`acc[ch] / REC_avg`, 0 방향 절삭)으로 평균화하고, 4개의 signed32 결과를 저장한다. ADC 채널 전역 ID는 HDF5 변환기에서 AI0–3에 0–3을 부여한다.

입력 frame rate가 `f_adc_in`인 경우 연속 평균화의 이상적인 기록 frame rate는 `f_adc_in / REC_avg`이다. Control 기록 속도는 `f_control_in / Control_REC_avg`이다. 모니터링은 `f_control_in`의 전체 56B 프레임 경로를 유지한다. 두 주파수의 실제 값 및 시간 정렬은 이번 시험으로 확정하지 않았다.

### 3.4 AI Offset 및 Control 기록 평균

AI Offset은 Main AVG 출력 직후에서 signed32 count를 뺀다. signed33 차를 계산한 후 signed32 범위로 saturation하고, 별도의 파이프라인 레지스터를 추가하지 않는다. AXI shadow register는 초기 0이며 기존 APPLY toggle CDC를 통해 ADC clock domain의 active register에 반영된다. 보정 후 AVG0~3는 CORDIC0/1, PID2/3 General 입력 normalizer, Control DMA에 공통 사용된다. PID0/1은 Phase PID로 CORDIC 선택에 따라 간접 영향을 받을 수 있다. CORDIC2 raw 및 독립 ADC Recording은 변경되지 않는다. GUI나 HDF5에서 이미 보정된 AVG에 Offset을 다시 빼지 않는다.

Control Recorder v3는 선택 채널의 연속 N개 입력 프레임을 non-overlapping block으로 평균한다. signed AVG/PID와 unsigned AO를 각각 올바르게 해석하여 int64 누적, 0 방향 정수 절삭 후 원래 자료형으로 저장한다. N=1은 기존 선택 기록과 동일한 방식으로 복사한다. 평균 처리된 프레임만 ring/ACK/Live/Spill로 전달한다. 네트워크 단절 사이에도 누적을 유지하고 새 세션에서 초기화한다. STOP 시 N개 미만인 마지막 블록은 폐기한다. PHASE 선택은 N=1만 허용한다. 세 평균(Main AVG, ADC REC_avg, Control REC_avg)은 서로 독립 설정이며 PS 기록 평균은 PL 제어 설정을 변경하지 않는다. 실제 PS 부하에 따른 장시간 성능은 별도 측정 대상이다.

## 4. PC GUI 제어 및 AXI 레지스터 인터페이스

GUI는 SSH `devmem`을 사용하여 설정 레지스터를 쓰고 마지막에 APPLY를 수행한다. 실제 피드백 루프는 FPGA 내부에서 동작하며 GUI 갱신(33ms 목표)은 PID 제어 주기가 아니다.

### 4.1 소프트웨어에서 확인된 주소 맵

BASE = `0x43C10000`. 전체 RTL 레지스터 맵이 아니라 현재 GUI의 쓰기 인터페이스이다.

| 항목 | BASE 기준 offset |
|---|---|
| 평균 shift | `0x014` |
| CORDIC0 X/Y | `0x018 / 0x01C` |
| CORDIC1 X/Y | `0x020 / 0x024` |
| CORDIC2 X/Y | `0x028 / 0x02C` |
| AI0 / AI1 / AI2 / AI3 Offset | `0x030 / 0x034 / 0x038 / 0x03C` (signed32 count) |
| PID0 CTRL / input select | `0x040 / 0x044` |
| PID0 setpoint | `0x050` |
| PID0 Kp / Ki / Kd | `0x054 / 0x058 / 0x05C` |
| PID0 min / max | `0x060 / 0x064` |
| AO0 / AO1 / AO2 / AO3 base | `0x140 / 0x160 / 0x180 / 0x1A0` |
| AO4 / AO5 base | `0x1D0 / 0x1E8` |
| APPLY | `0x1C0` (write 1) |

AO block offset: SOURCE `0x00`, MANUAL `0x04`, GAIN `0x08`, OFFSET `0x0C`, MIN `0x10`, MAX `0x14`.

### 4.2 수치 표현 및 운용 한계

- 평균 설정 콤보는 index를 shift 레지스터에 기록하도록 설계되어 있다. UI 선택은 1, 2, 4, ... 1024 avg이다.
- AI Vref 기본값 4 V, AI Offset 기본 입력값 0 V. `round(Offset_V * 2**23 / Vref)`를 signed32로 범위 검사하여 쓰고 마지막 APPLY로 반영한다. GUI 입력 초기값과 실제 적용된 레지스터는 동일하다고 가정하지 않는다.
- AO FPGA 초기 DAC 코드는 16bit `0x8000`, 20bit `0x80000` midscale로 유지한다. GUI 기본 환산 범위 0~5 V와 실제 물리 출력은 구분한다.
- GUI PID0 Setpoint는 rad → signed BAM32, Kp/Ki/Kd는 signed Q16.16으로 변환된다. 현재 UI 입력은 Phase0/1/2/OFF이므로 범용 PID 저장 구조와 별개로 **GUI의 설정 기능은 현재 phase-oriented PID0 인터페이스**이다. PID1–3의 기록 및 AO source 선택을 PID1–3 전체 설정 기능으로 해석하지 않는다.
- AO 물리 환산은 `code_max=65535` 또는 `1048575`를 사용하여 min~max 범위를 선형 변환한다. AO gain은 Manual unity(raw 65536), PID raw 1(16bit) 또는 raw 16(20bit). 코드의 AO 연산 가정은 `(source * gain >> 16) + offset`이다.
- AO min/max는 물리 환산 범위이며 하드웨어 안전 한계를 독립적으로 보장하지 않는다. 실제 회로와 장비의 허용 범위 확인 후 Apply 한다.
- PID0 출력 제한은 선택 AO 해상도·center로부터 계산된다. 여러 AO를 서로 다른 조건으로 설정할 때 PID0 제한이 함께 갱신되는 현재 GUI 동작을 고려해야 한다.
- `PID Reset`은 별도 devmem 명령으로 bit1을 assert하며 APPLY 버튼을 요구하지 않는다. Enable 버튼은 GUI 상태를 바꾸고 일반 설정은 Apply 시 전송된다.

## 5. PS Linux 드라이버 및 데몬

### 5.1 Control IIO 모듈

`control_iio_stream.c`는 `jpark,control-iio-stream` DT compatible 및 DMAengine RX IIO buffer를 사용하며 16 scan channels를 제공한다. ADI Linux 소스 기준 commit `2e8908932dfd`, 실제 보드 커널 보고 `6.1.70-284114-g2e8908932dfd`. 이전 모듈 및 새 모듈의 vermagic 문자열에 차이가 보고되었지만 실제 로드 성공이 확인됐다. 재배포 시 현 커널과 모듈 조합을 검증한다.

WSL Ubuntu 빌드 경로(기존 검증 명령):

```bash
mkdir -p /tmp/control_iio_build
cp /mnt/c/hdl_clean/ao_iio_driver/control_iio_stream.c \
   /mnt/c/hdl_clean/ao_iio_driver/Makefile /tmp/control_iio_build/
make -C /home/coolj/linux_adi M=/tmp/control_iio_build \
  ARCH=arm CROSS_COMPILE=arm-linux-gnueabihf- modules
```

Makefile의 핵심은 `obj-m += control_iio_stream.o`이다. 보드 배포 위치 `/root/control_iio_stream.ko`. `control-iio-stream.service`가 부팅 시 로드한다. 드라이버 서비스의 전체 실제 unit은 보드에서 회수하여 보존한다.

### 5.2 Control 데몬 v3

`control_recordd_v3.c`는 `control_stream` IIO를 검색, 채널 전체 enable, buffer length 128, 32-frame 요청 단위로 읽고 complete frame 단위로 처리한다.

- `/run/control_monitor.sock`: 모니터링 전용 Unix socket, 최대 4 클라이언트. 모니터링 전송은 비차단이며 느린 클라이언트의 데이터 손실을 허용하는 표시용 경로이다.
- `/run/control_record.sock`: 기록 명령 및 데이터 전송용 socket. 기록 세션 한 개만 활성 상태로 관리한다.
- `control_monitor_client_v1.py`: 모니터 socket 데이터를 SSH stdout으로 전달한다.
- `control_record_client_v2.py`: 기록 socket과 SSH 사이의 메시지/ACK 연결 역할을 한다.
- 기록 세션이 없더라도 IIO 수집과 모니터링은 계속된다. 정상 종료된 기록의 Spill 파일은 삭제되지 않는다.

실제 배포는 원래 v2 서비스 unit을 그대로 보존하고 `/etc/systemd/system/control-stream.service.d/override.conf`에서 ExecStart를 v3로 지정하는 방식이다.

```ini
[Service]
ExecStart=
ExecStart=/root/control_recordd_v3
```

컴파일, service restart, rollback 및 BOOT 배포 상세는 [빌드 매뉴얼](BUILD_AND_DEPLOY.md)을 참조한다. 2026-12-07 v3 컴파일 및 active/running, 기존 Monitor 56B 수신이 확인되었다. v3 전환 이후 별도 재부팅 테스트는 수행하지 않았다.

### 5.3 ADC Recorder v6

ADC는 기존 독립 데몬 `ad7768_recordd_v6` 및 `/root/ad7768_stream_client_v4` 바이너리를 사용한다. GUI에서 ADC REC Start 시 이전 ADC recorder를 정리한 후 현재 `REC_avg`와 ring 설정으로 새 recorder를 실행한다. `/run/ad7768_stream.sock` 준비 확인 후 PC receiver를 시작한다. Control 데몬은 재시작하지 않는다.

ADC Recorder v6는 4096-frame ring을 사용한다. 저장소 기본 `/root`. 실제 보드 소스, 실행 파일, 빌드 옵션을 보존할 것. 현재 검증 기준은 v6/v4/v11 조합이며 별도로 존재하는 v7/v12 등과 혼용하지 않는다.

## 6. 네트워크, 샘플 인덱스, 장애 복구

### 6.1 전송 프로토콜

| 항목 | ADC | Control |
|---|---|---|
| 전송 | SSH + board stream client | SSH + board record client |
| Handshake | `AD7768IX` 기반 104B 헤더 | JSON schema-v2 header (rec_avg 포함), packet framing |
| ACK | `ACKIDX00` + little endian uint64 next index | client를 통한 `A <next_index>` |
| 세션 | run ID 및 session ID | run ID, session ID, start timestamp 및 layout |
| Live rotation | 기본 60초 | 기본 60초 |
| 재접속 대기 | 기본 2초 | 기본 2초 |

ACK는 PC가 소비한 마지막 인덱스 다음 값을 의미한다. PC 디스크의 모든 ACK 데이터가 즉시 물리적으로 영속화되었음을 의미하지는 않는다. ADC receiver는 기본 5초 flush/fsync 정책과 종료 시 fsync를 사용하고, Control receiver도 세그먼트 종료 시 최종화한다. PC 전원 장애를 네트워크 단절 테스트의 보장 범위에 포함하지 않는다.

### 6.2 상태 전이

```mermaid
stateDiagram-v2
  [*] --> Idle
  Idle --> Live: REC Start
  Live --> Spill: socket 전송 실패/연결 종료
  Spill --> Live: 같은 세션 재접속
  Live --> Idle: REC Stop 및 board 확인
  Spill --> Idle: 네트워크 복구 후 명시적 STOP
  Live --> Error: I/O 또는 ring 초과 등
  Spill --> Error: 저장소 쓰기 오류 등
```

Ring은 4096 frames의 전환용 이력이며 장애 전체를 RAM에 담는 저장소가 아니다. 전송 실패 시 마지막 ACK 이후 데이터를 Ring에서 Spill로 옮긴 후 새 데이터를 보드 파일에 계속 추가한다. 재접속 시 현재 Spill을 마무리하고 새 Live 구간을 시작한다. 정상 STOP 과정에서도 ACK 경계와 종료 순서 때문에 마지막 Spill이 발생할 수 있다. Control에서는 0-byte Spill도 관찰되었다.

네트워크 물리 단절과 TCP/SSH 실패 인식은 동시가 아닐 수 있다. 장애 중 수집 보장은 Ring 내 ACK 지연, 보드 저장 속도, 남은 공간 및 DMA 동작을 전제로 한다. Ring 보존 시간은 `4096 / 기록 frame rate`초이다. 기존 ADC/Control 구조는 장애별 Spill 파일을 만들며 별도의 파일 크기 회전 정책은 적용하지 않는다.

### 6.3 Sample Index 의미

- ADC: averaged frame의 순번. 데몬 선행 수집으로 첫 PC 저장 index가 0보다 클 수 있다.
- Control: 기록 세션 시작 시 0으로 초기화되는 평균 후 선택 기록 frame의 순번.
- 저장 구간은 `[first_sample_index, first_sample_index + num_frames)`로 표현한다.
- 서로 다른 스트림의 index 숫자는 같은 물리 시각을 의미하지 않는다.
- index 연속성은 Recorder가 받은 프레임 순서의 연속성 검사이다. FPGA에서 생성된 모든 샘플이 DMA로 수집되었는지 검증하려면 하드웨어 카운터/시퀀스 또는 별도 측정이 필요하다.

## 7. PC 파일 형식 및 HDF5

ADC는 `record_YYYYMMDD_HHMMSS_NNNN.bin` 및 `.bin.meta`(key=value). Control은 `control_<run_id>_<session_id>_<first_index:016d>.bin` 및 JSON `.bin.meta`. 두 형식 모두 바이너리 내부에 메타데이터 헤더를 포함하지 않는 프레임 배열이다. Spill은 보드에서 별도 파일에 저장한다.

ADC 메타데이터: run_id, session_id, first_sample_index, num_frames, rec_avg, frame_bytes. Control schema2는 `rec_avg`를 포함하고 추가로 stream_type, kind, start_timestamp_ns, channel_mask, sample_rate_hz, channels 배열을 갖는다. `start_timestamp_ns`는 데몬 CLOCK_REALTIME 기반 기록 시작 시각이며 첫 ADC/Control 하드웨어 샘플의 공통 타임스탬프가 아니다.

후처리는 해당 run/session의 파일만 회수하고 Strict 재구성 후 HDF5에 담는다. GUI v5는 REC 시작 요청 시 각 저장 폴더에 `adc_settings_*.json` 또는 `control_settings_*.json`을 별도 생성한다. 마지막 성공한 GUI APPLY 기록, Vref/Offset, Main AVG, PID0, CORDIC, AO, 레지스터 및 기록 설정을 포함한다. 미설정/실패 후 불확실 값은 null이며 외부 devmem/보드 리셋은 추적하지 않는다. Recording 중 Apply/PID Reset은 비활성화한다. 변경 이력 추적은 제외한다. JSON은 run/session 자동 연결이 아닌 사용자 선택으로 대응한다. HDF5 schema1에는 `/ADC`와 `/Control` 그룹, 채널별 dataset, 독립 uint64 `sample_index`, `source_metadata`, 원본 SHA-256 및 설정 관련 attributes가 포함된다. 변환기 v3는 선택한 JSON을 `/Settings/ADC`, `/Settings/Control`에 보존하고 `rec_avg` 및 Control mask 일치 여부를 검증한다. 이전 Control metadata에 rec_avg가 없으면 1로 처리한다. 알려진 rate를 전달할 때만 각 그룹의 첫 저장 frame 기준 `time_s`가 생성된다. HDF5 루트 `streams_synchronized=False`는 의도적인 표현이다. 세부 명령은 [복구 매뉴얼](SPILL_AND_DATA_CONVERSION.md)을 참고한다.

## 8. 성능 및 저장 용량 산정

평균 후 기록 frame rate를 각각 `f_A`, `f_C`, 평균 전 Control frame rate를 `f_C_in`, Control 선택 폭을 `B_C`라고 두면:

```text
ADC payload B/s       = 16 * f_A
Control payload B/s   = B_C * f_C
Total recording B/s   = 16*f_A + B_C*f_C
Monitor payload B/s   = 56 * f_C_in (전체 프레임 전달 기준)
Spill required bytes  = sum(record payload rate * outage seconds)
```

예시(측정값 아님): 두 기록이 각각 10 kframe/s이고 Control 14채널이면 기록 payload 합계 640,000 B/s, 1시간 약 2.304 GB, 60초 장애 약 38.4 MB. 실제 네트워크는 SSH/프로토콜 오버헤드 및 모니터링 트래픽을 추가로 고려한다. HDF5는 두 uint64 sample_index, 선택적 time_s 및 메타데이터/컨테이너 오버헤드 때문에 BIN보다 커질 수 있다. 실제 f_A/f_C 및 최대 안정 기록 속도는 별도 측정해야 한다.

## 9. 2026-12-02 실기 검증 기록

| 시험 | 결과 |
|---|---|
| Control 3채널 GUI 기록 | 37,632 frames × 10B = 376,320B; mask 0x0441 |
| ADC 단독 GUI 기록 | REC_avg 64, 34,373 × 16B = 549,968B |
| 동시 기록 | ADC 75,760 frames, Control 45,952 frames; Control mask 0xFFCF, 48B |
| Control 네트워크 단절 | 동일 session에서 Live→Spill→Live→Spill, 아래 표와 같이 연속 |
| Control Spill 회수 | 2개 파일, 총 60,288 frames, 2,893,824B |
| Control Strict 재구성 | 169,600 frames, 8,140,800B, gaps=0, overlaps=0 |
| ADC Spill 회수/Strict 재구성 | 161,920 frames, 2,590,720B, gaps=0, overlaps=0 (관측 index 범위) |
| HDF5 변환 | `experiment_test.h5`, 15,799,528B |
| HDF5 내용 비교 | 18개 채널 + 2 sample_index 배열 원본과 `np.array_equal` 모두 통과 |

Control run `1796135089487927050_450`, session 3:

| 구간 | 시작 | 종료(exclusive) | frames |
|---|---:|---:|---:|
| Live 1 | 0 | 64512 | 64512 |
| Spill 1 | 64512 | 118912 | 54400 |
| Live 2 | 118912 | 163712 | 44800 |
| Spill 2 | 163712 | 169600 | 5888 |

Control 재구성 SHA-256: `7707603cad6392aa169c6d0dab41c0416193f7a01a3e17b74f5dd6c098cec046`.

ADC run `20261202_063622_1759`, session 1: Live `[7616,165568)`, Spill `[165568,169536)`. 이 시험에서는 ADC Live가 한 파일이므로 ADC의 실제 연결 실패 및 재접속 시점을 독립적으로 입증하지 않는다. 이전 ADC 시험에서는 재접속 후 연속 index 복구를 확인했다. 0~7615 및 관측 마지막 이후의 ADC 프레임 존재 여부는 이 시험의 Strict 결과로 확정할 수 없다.

### 9.1 2026-12-07 신규 실기 검증

- FPGA AI Offset build: WNS +0.340 ns, TNS 0, WHS +0.014 ns, THS 0, WPWS +1.100 ns, TPWS 0. 타이밍 충족, bit/XSA 생성 성공.
- `BOOT_ai_offset.BIN` 생성 및 `/boot/BOOT.BIN` 배포, SHA-256 일치 후 재부팅 성공. IIO device1/2/3 및 서비스 active 확인.
- AI0 +100000 count 시험: AVG0 95608.88 → -4393.90, delta -100002.79. AVG1/2/3 delta -1.91/-50.08/+23.23. AI0 0으로 복원 명령 실행. AI1~3 개별 및 음수 입력, CORDIC/PID 내부 영향 실측은 별도 수행하지 않았다.
- v2 Monitor 5초 71552 frames/4006912 B, v3 Monitor 5초 71296 frames/3992576 B, 둘 다 remainder 0. GUI v5 정상 작동 사용자 확인.

| 항목 | Control REC_avg 1 | Control REC_avg 64 |
|---|---:|---:|
| run_id | `1796642979329966714_1393` | 동일 |
| session_id | 1 | 2 |
| 저장 frames | 147008 | 2308 |
| frame bytes | 48 | 48 |
| 예상 BIN bytes | 7056384 | 110784 |
| mask | `0xFFCF` | `0xFFCF` |
| rec_avg metadata | 1 | 64 |
| GUI 설정 JSON | 생성 | 생성 |

두 약 10초 실험에서 저장량은 약 1/63.7로 감소했다. 서로 다른 녹화 구간이므로 동일 입력 블록의 평균값을 직접 대조한 시험은 아니다. v3 동시 기록 시험은 사용자 판단에 따라 생략했으며, 최신 버전의 실제 Spill 복구/HDF5 변환은 아직 미실시이다. 12-02 실기 결과와 혼동하지 않는다.

## 10. 배포 및 Git 기준 버전

```text
AD7768_PID/
  PC/                    # 아래 PC 9개 파일 + requirements.txt
  PS/                    # 아래 PS 소스 및 unit / driver
  PL/                    # RTL, BD/Tcl, constraints, 빌드 설정
  docs/
    SYSTEM_WHITEPAPER.md
    UI_USER_MANUAL.md
    SPILL_AND_DATA_CONVERSION.md
    BUILD_AND_DEPLOY.md
  README.md
  .gitignore
```

| 계층 | 기준 파일 |
|---|---|
| PC | `PIDctrl_recording_control_v5.py`, `PIDctrl_ai_offset_rec_avg.ui`, `ad7768_receiver_v11.py`, `ad7768_spill_fetch_v1.py`, `ad7768_reconstruct_v3.py`, `control_receiver_v2.py`, `control_spill_fetch_v2.py`, `control_reconstruct_v2.py`, `recordings_to_hdf5_v3.py` |
| PS Recorder | `ad7768_recordd_v6.c`, `ad7768_stream_client_v4.c`, `control_recordd_v3.c`, `control_monitor_client_v1.py`, `control_record_client_v2.py` |
| PS IIO 및 배포 | `control_iio_stream.c`, Makefile, DT 소스/DTB, `control-iio-stream.service`, 실제 v2 `control-stream.service` + v3 `override.conf` |
| PL | 사용 중인 BOOT `BOOT_ai_offset.BIN` (`C:\hdl_clean\boot_test\BOOT_ai_offset.BIN`), 해당 RTL/BD/XDC/Tcl, FPGA 빌드 버전/설정 |

커널 모듈, BOOT, bitstream 등 생성물은 Git release 또는 별도 버전 관리된 배포 번들에 보존 가능하다. 실제 보드의 unit 및 실행 파일은 재현을 위해 회수하고 해시 기록을 권장한다. AI Offset RTL 4개 파일은 검토했지만 전체 PL, DT, 드라이버 소스는 제공되지 않았으므로 해당 소스 자체를 백서가 대체하지 않는다.

WSL 환경 의존: `numpy`, `PySide6`, `pyqtgraph`, `h5py`, OpenSSH. 정확한 설치 버전은 현 venv에서 `python -m pip freeze`로 확보한다. SSH alias `ad7768` (root, port 2022 환경 기준)는 사용자 환경에서 설정한다. SSH private key, 실험 데이터, 내부 IP/credentials, `*:Zone.Identifier`, `.bak`, `__pycache__`, venv는 Git에 넣지 않는다.

## 11. 남은 검증과 리스크

| 항목 | 현재 상태 / 후속 과제 |
|---|---|
| 하드웨어 샘플 무손실 | Recorder index만으로 입증 불가. 생성 카운터, DMA/overflow 검증 및 장시간 부하 시험 필요 |
| 실제 주파수 | PL 설정 및 ADC 입력 주기 확인, 기록 rate 메타데이터 보완 |
| 동기화 | 공통 hardware timestamp/trigger/counter, pipeline latency 및 세션 시작 오프셋 확보 필요 |
| GUI 모니터 재접속 | 현 `SSHControlStream`에는 자체 재접속 루프가 없다. Recorder의 재접속과 별개로, 종료된 모니터 SSH 세션은 GUI 재실행 등이 필요할 수 있다 |
| 전원/디스크 장애 | 네트워크 단절 시험만으로 보장하지 않음. 공간/쓰기 실패/전원 장애 및 fsync 정책 검증 필요 |
| 종료 경계 | tail Spill 회수 필수; Control expected-end는 독립적 STOP 최종 인덱스가 있는 경우에만 전체 종료 경계 검증으로 해석 |
| 반복성 | 장시간·고속·반복 장애, GUI 독립 버튼 상태, 동일 구성 재부팅 후 시험을 추가 수행 |
| 버전 재현 | 실제 배포 unit 및 PL/DT/kernel 설정, 패키지 버전, 하드웨어 calibration을 추가 보존 |

## 12. 근거 및 변경 이력

- 2026-11-25 인계 문서 `zedboard_handoff_2026-11-25(1).md`: DMA/IIO 주소, 56B 확장, 모듈 빌드 및 당시 환경.
- 이전 백서 및 2026-12-02 사용자 실기 출력: 기존 v2/v1 조합의 단독/동시 기록, Control 네트워크 단절, 양쪽 복구 및 HDF5 비교.
- 최신 소스: `ai_offset_avg_rtl.zip`의 RTL/BD 4개 파일, `system_project(9).tcl`, `control_recording_avg_upgrade.zip`의 v5 GUI/UI, v3 PS 및 변환기, v2 Control 도구, 기존 ADC v6/v11/v1/v3 소스.
- 2026-12-07 사용자 실기 출력 및 12-08 사용자 확인: FPGA build/BOOT 및 AI0 시험, v3 전환, GUI 및 평균 기록, 정상 common 프로젝트 배치.
- 문서 기준일 이후 파일 버전이나 PL 설정이 바뀌면 ABI/명령/검증 표를 함께 업데이트한다.
