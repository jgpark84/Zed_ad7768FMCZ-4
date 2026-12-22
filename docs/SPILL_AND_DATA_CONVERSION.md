# Spill 회수, 데이터 재구성 및 HDF5 변환 매뉴얼

기준: 2026-12-22 / ADC daemon v9·Receiver v14 / Control daemon v5·Receiver v4 / HDF5 converter v4.

관련 문서: [빌드 및 배포](BUILD_AND_DEPLOY.md) · [시스템 백서](SYSTEM_WHITEPAPER.md) · [UI 운용 매뉴얼](UI_USER_MANUAL.md)

## 1. 목적 및 데이터 보존 원칙

본 문서는 GUI에서 기록된 Live 세그먼트와 ZedBoard의 Spill 데이터를 회수, 무결성 검사, 시간 순서(각 스트림의 Sample Index 순서)대로 재구성한 후 하나의 HDF5로 변환하는 실제 운용 절차이다.

```mermaid
flowchart LR
    A[PC Live BIN + META] --> R[Strict reconstruct]
    S[ZedBoard Spill BIN + META] --> F[SSH fetch]
    F --> R
    R --> B[Reconstructed BIN + META]
    J[GUI 시작 설정 JSON] --> H
    B --> H[HDF5 변환]
    H --> V[원본 데이터 비교]
```

ADC와 Control은 별도로 회수·복구하고 HDF5 단계에서만 한 파일로 묶는다. 원본과 메타데이터를 삭제하거나 덮어쓰지 않는다. Spill은 기록 중 네트워크 장애뿐 아니라 정상 STOP 과정에서도 생길 수 있으므로 매 실험 후 확인한다. 네트워크 재연결은 Live 기록의 재개이며 과거 Spill이 자동으로 PC에 다운로드되는 것을 의미하지 않는다.

## 2. 준비 및 파일 구조

아래 현재 버전의 명령은 WSL Ubuntu에서 실행한다. GUI에서 ADC와 Control 기록을 정상 종료하고 보드 전원을 유지한다. 네트워크/SSH 연결 및 PC와 보드 저장 공간을 확인한다.

```bash
cd ~/git_work/Zed_ad7768FMCZ-4/pc
source /mnt/c/Users/coolj/jpark/.pidvenv/bin/activate
python -c 'import numpy, h5py; print("OK")'
ssh -o BatchMode=yes ad7768 'echo SSH_OK; df -h /root'
ssh ad7768 'python3 /root/recording_status.py adc T'
ssh ad7768 'python3 /root/recording_status.py control T'
```

회수 대상 스트림이 정지된 상태인지 확인한다. ADC daemon이 유휴 상태에서 실행되지 않는 것은 정상이다.
필요 시 `python -m pip install numpy h5py`. 회수 및 복원 도구는 표준 라이브러리만 사용한다.

| 프로그램 | 역할 |
|---|---|
| `ad7768_spill_fetch_v4.py` | ADC Spill 회수 |
| `ad7768_reconstruct_v6.py` | ADC 인덱스 기반 복구 |
| `control_spill_fetch_v4.py` | Control Spill 회수 |
| `control_reconstruct_v4.py` | Control 인덱스 기반 복구 |
| `recording_index_common.py` | 공통 메타 및 파일명 해석 |
| `recording_recovery.py` | 공통 회수·재구성 로직 |
| `recordings_to_hdf5_v4.py` | ADC 및/또는 Control HDF5 변환 |

모든 PC 프로그램은 Git의 pc/에 함께 보관한다.

### 2.1 작업 경로 설정

실제 실험 폴더에 맞추어 변수를 설정한다.

```bash
BASE=/mnt/c/Users/coolj/jpark/recordings/experiment_001
ADC="$BASE/adc"
CTRL="$BASE/control"
OUT="$BASE/reconstructed"
mkdir -p "$OUT"
```

권장 구조:

```text
experiment_001/
  adc/
    record_idx_*.bin
    record_idx_*.bin.start.meta
    record_idx_*.bin.meta
    adc_settings_*.json
    spill/
      spill_idx_*.bin
      spill_idx_*.bin.start.meta
      spill_idx_*.bin.meta
  control/
    control_idx_*.bin
    control_idx_*.bin.start.meta
    control_idx_*.bin.meta
    control_settings_*.json
    spill/
      spill_control_idx_*.bin
      spill_control_idx_*.bin.start.meta
      spill_control_idx_*.bin.meta
  reconstructed/
    adc.bin
    adc.bin.meta
    control.bin
    control.bin.meta
  experiment.h5
```

최종 메타가 없는 비정상 종료 파일도 시작 메타가 있으면 복구할 수 있다. 복구 도구는 기존 출력 파일을 덮어쓰지 않는다. 원본과 산출물을 별도 폴더로 구분하는 것을 권장하며, 같은 폴더를 쓸 경우 재구성 출력은 원본 파일명 패턴과 구별되는 이름을 사용한다.

## 3. 메타데이터, 인덱스 및 세션

### 3.1 저장 구조

| 종류 | 파일명 |
|---|---|
| ADC PC | `record_idx_<run>_<session>_<first>.bin` |
| ADC PS | `spill_idx_<run>_<session>_<first>.bin` |
| Control PC | `control_idx_<run>_<session>_<first>.bin` |
| Control PS | `spill_control_idx_<run>_<session>_<first>_p<serial>.bin` |

first는 평균 후 저장 프레임 기준의 첫 번째 인덱스이다. 파일 분할 번호나 timestamp가 아니다. Control Spill의 p 번호는 파일 구분용이다.

PC와 PS는 각각 구간 파일을 연 시점의 monotonic time 기준 약 60초마다 다음 쓰기 시 분할한다. 분할을 서로 동기화하지 않으며 파일별 프레임 수는 고정하지 않는다. 정상 전송 중 PS가 모든 데이터를 중복 저장하는 구조가 아니며, 연결 단절이나 미확인 프레임 보존이 필요한 경우에 Spill을 기록한다. 정상 Stop에서도 마지막 미확인 프레임으로 작은 Spill이 생길 수 있다.

- 시작 메타: `<file>.bin.start.meta`, 첫 payload 전에 생성, 최종 num_frames는 기록하지 않는다.
- 종료 메타: `<file>.bin.meta`, 구간 종료 시 독립 생성, 최종 num_frames 포함.
- 시작 메타는 주기적으로 수정하지 않는다.
- 구간 메타가 모두 없는 indexed 파일은 같은 run/session의 유효한 session metadata와 파일명으로 복구할 수 있는 경우가 있다. 세션 포맷 확인 없이 임의 해석하지 않는다.

### 3.2 ADC

고정 4채널 AI0~AI3, signed int32 little endian, 유효 24bit, 16 bytes/frame. 메타는 key=value 형식이다. 아래는 기존 12-02 실기에서 확인한 메타 형식 예시이다.

```ini
run_id=20261202_063622_1759
session_id=1
first_sample_index=7616
num_frames=157952
rec_avg=64
frame_bytes=16
```

최신 시작 메타에는 num_frames가 없고 최종 메타에는 포함된다. ADC는 기존 daemon-wide 평균 후 출력 인덱스를 유지하므로 첫 관측 인덱스가 0이 아닐 수 있다.

### 3.3 Control

JSON schema_version=2 형식이며 GUI 선택 채널만 packed frame으로 보존한다. 56B는 PL에서 PS에 전달되는 전체 프레임 크기이고 기록 파일의 stride는 선택 채널에 따라 달라진다.

다음은 2026-12-21 Session 1의 시작 메타에서 확인한 레이아웃 예시이다.

```json
{
  "schema_version": 2,
  "stream_type": "control",
  "kind": "live",
  "run_id": "1797839679328870370_21732",
  "session_id": 1,
  "start_timestamp_ns": 1797840045275764292,
  "first_sample_index": 0,
  "frame_bytes": 12,
  "channel_mask": 4099,
  "sample_rate_hz": 250,
  "rec_avg": 32,
  "channels": [
    {"id": 4, "name": "AVG0", "dtype": "<i4", "offset": 0, "valid_bits": 32},
    {"id": 5, "name": "AVG1", "dtype": "<i4", "offset": 4, "valid_bits": 32},
    {"id": 16, "name": "PID0", "dtype": "<i4", "offset": 8, "valid_bits": 32}
  ]
}
```

이 세그먼트의 최종 메타에는 num_frames=12648이 기록되었다.
PHASE 채널 선택은 rec_avg=1에서만 유효하다. Control 인덱스는 세션별 0부터 시작한다. 데이터는 마스크 비트 순서로 저장되며 channels의 offset, dtype, valid_bits로 해석한다. 기존 schema 2 메타에서 rec_avg가 없으면 1로 처리하는 호환 경로가 있다.

### 3.4 프레임 및 세션 검증

기록 폴더에서 실제 run/session을 각각 선택한다.

```bash
ls -lh "$ADC" "$CTRL"
find "$ADC" "$CTRL" -maxdepth 1 -name '*.bin.start.meta' -print
find "$ADC" "$CTRL" -maxdepth 1 -name '*.bin.meta' -print
```

원본 메타 내용 또는 파일명에서 ID를 읽는다. ADC와 Control의 run/session은 서로 달라도 정상이다. 두 스트림이 같은 실험에 대응하는지는 운용자가 확인한다.
구간은 [first, first + num_frames)로 표현한다.

- 종료 메타 있음: 파일 크기 = num_frames × frame_bytes 이어야 한다.
- 시작 메타만 있음: 실제 파일 크기를 frame_bytes로 나눈 몫이 복원 가능한 완전한 프레임 수이다.
- 불완전한 마지막 바이트는 복구 결과에서만 제외하고 원본을 변경하지 않는다.
- 시작/종료 메타의 세션 및 레이아웃은 일치해야 한다.

## 4. Spill 회수

Fetch는 지정한 run/session의 Spill을 찾는다. 폴더의 파일명 및 관련 메타/크기를 조사하지만 다른 세션의 전체 payload나 전체 PC 실험 데이터를 읽어 검사하는 방식은 아니다. 기존의 legacy 파일에서는 ID를 판별하기 위해 메타를 추가로 확인할 수 있다.

회수 대상은 종료된 세션으로 제한하여 운용한다. 도구는 회수 중 파일 변경 여부를 검사하지만, 그 검사만으로 세션이 이미 종료되었음을 보장하지 않는다.

### 4.1 ADC

기본 원격 위치는 /root이다. 아래 ID는 형식 예시이므로 실제 값으로 바꾼다.

```bash
ADC_RUN=20261202_063622_1759
ADC_SESSION=1

python3 ad7768_spill_fetch_v4.py "$ADC" \
    --run-id "$ADC_RUN" --session-id "$ADC_SESSION" --dry-run

python3 ad7768_spill_fetch_v4.py "$ADC" \
    --run-id "$ADC_RUN" --session-id "$ADC_SESSION"
```

### 4.2 Control

기본 원격 위치는 /root/control_spill이다. 아래는 실기 Session 5의 ID 형식 예시이며 실제 선택 세션을 사용한다.

```bash
CTRL_RUN=1797839679328870370_21732
CTRL_SESSION=5

python3 control_spill_fetch_v4.py "$CTRL" \
    --run-id "$CTRL_RUN" --session-id "$CTRL_SESSION" --dry-run

python3 control_spill_fetch_v4.py "$CTRL" \
    --run-id "$CTRL_RUN" --session-id "$CTRL_SESSION"
```

결과는 원래 기록 폴더의 spill/에 저장된다. 기본 SSH alias는 ad7768, 다른 환경은 --host 및 --remote-dir로 지정 가능하다.
--dry-run은 회수 후보를 확인하고 파일을 전송하지 않는다.

회수 중 원격 파일 크기/mtime 및 관련 메타 변경을 검사한다. 재회수 시 같은 파일을 다시 받으면서 기존 파일과 내용 비교할 수 있다. 기존 파일과 충돌하면 오류를 내며 덮어쓰지 않는다. 원격 Spill은 삭제하지 않는다.

Matched=0은 해당 조건과 일치하는 Spill을 발견하지 못했다는 의미이다. 전체 세션 무손실을 입증하지 않는다. 정상 Stop 때도 tail Spill이 발생할 수 있으므로 분석 전 확인한다.

## 5. Strict 복원

### 5.1 공통 복원 원칙

- 원본 BIN 및 유효한 메타에서 세션, frame_bytes, rec_avg, Control 채널 레이아웃을 검증한다.
- 인덱스로 정렬하고 [start, end) 범위의 겹친 부분을 제거한다.
- 같은 시작 인덱스에서는 Live가 Spill보다 우선 정렬된다.
- 겹친 payload의 실제 값 비교는 자동으로 수행하지 않는다. 무결성 요구가 높으면 별도로 바이트 비교한다.
- gap이 있으면 Strict 복원은 출력 파일을 만들지 않는다.
- --verify-only는 통합 BIN을 작성하지 않고 인덱스, 구간 및 메타/크기를 검사한다.
- --expected-end는 독립적으로 확보한 보드의 최종 exclusive index 확인용이다. 입력 파일에서 계산한 마지막 index를 다시 전달하는 것은 독립 검증이 아니다.
- 현재 출력 이름이 이미 존재하면 다른 이름을 지정한다. 시작/종료 원본 파일은 수정하지 않는다.

### 5.2 ADC 복원

```bash
python3 ad7768_reconstruct_v6.py "$ADC" \
    --run-id "$ADC_RUN" --session-id "$ADC_SESSION" --verify-only

python3 ad7768_reconstruct_v6.py "$ADC" \
    --run-id "$ADC_RUN" --session-id "$ADC_SESSION" --strict \
    -o "$OUT/adc.bin"
```

복원 BIN의 길이는 관측된 인덱스 범위의 프레임 수 × 16이다. 첫 관측 이전 유실과 마지막 관측 이후 유실은 독립적인 시작/종료 경계 없이는 판단할 수 없다.

### 5.3 Control 복원

```bash
python3 control_reconstruct_v4.py "$CTRL" \
    --run-id "$CTRL_RUN" --session-id "$CTRL_SESSION" --verify-only

python3 control_reconstruct_v4.py "$CTRL" \
    --run-id "$CTRL_RUN" --session-id "$CTRL_SESSION" --strict \
    -o "$OUT/control.bin"
```

Control은 index 0부터 연속해야 한다. 정상 결과는 Gaps=0, 관측된 exclusive end, 제거된 overlap 수 및 SHA256을 출력한다. 복구 BIN과 JSON 메타는 HDF5 입력이 된다. 마지막 보드 인덱스를 제공하지 않으면 trailing loss cannot be ruled out 경고가 정상적으로 표시된다.

### 5.4 오류 및 이전 포맷

- GAP: 해당 원본 Live/Spill이 남아 있는지 확인 후 회수한다.
- OVERLAP: ACK 전달 경계 등으로 실제 중복이 생길 수 있다. 인덱스 기반 제거이며, 일치 여부는 별도 원본 비교로 확인 가능하다.
- Size mismatch: 종료 메타에 기록된 크기와 일치하지 않는 경우 원본을 확인한다.
- Mixed session/layout/rate: 실제 ID와 기록 조건을 확인한다.
- 비정상 종료 파일의 마지막 불완전 프레임은 복원에서 제외한다.
- 임의 zero padding, 보간, 인덱스 재작성 등으로 원본을 수정하지 않는다.

이전 포맷의 Live/Spill도 유효한 메타가 있으면 호환 경로로 처리한다. 이전 Control Live는 파일명에 시작 인덱스가 있고 같은 세션의 레이아웃을 확보했다면 메타 없이도 복구할 수 있다. 그러나 구형 Spill의 파일명에 실제 시작 인덱스가 없고 종료 메타도 없다면 자동으로 위치를 확정할 수 없으므로 별도 수동 복원과 가정 기록이 필요하다.

### 5.5 설정 JSON 보존

adc_settings_*.json 및 control_settings_*.json은 새 REC 시작 시 생성된다. Resume은 새 설정 JSON을 만들지 않는다. Strict 복구에는 BIN 및 메타만 사용되며 설정 JSON은 HDF5 단계에서 선택적으로 보존한다. 실제 세션에 대응하는 설정 파일은 시작 시각·실험 폴더 및 운용 기록으로 확인한다. 마지막 성공 GUI Apply의 발행 설정이며 hardware readback 또는 기록 중 설정 변경 이력은 포함하지 않는다.

## 6. HDF5 통합

### 6.1 기본 변환

```bash
python recordings_to_hdf5_v4.py \
  --adc "$OUT/adc.bin" --control "$OUT/control.bin" \
  -o "$BASE/experiment.h5"
```

입력은 Strict 복구 결과 `.bin`과 바로 옆 `.bin.meta`이다. ADC 또는 Control 하나만 지정해도 되며, 두 스트림을 함께 변환할 수도 있다. HDF5 변환기는 ADC gap/overlap/span과 크기를 검사하며 Control schema/layout 및 SHA-256을 검사한다. 원본을 변경하지 않으며 기존 HDF5 파일을 덮어쓰지 않는다.

Control만 변환하는 경우:

```bash
python recordings_to_hdf5_v4.py \
    --control "$OUT/control.bin" -o "$BASE/control.h5"
```

ADC만 변환할 경우 --adc "$OUT/adc.bin"을 사용한다.

설정 JSON을 보존하려면 실제 해당 세션에 대응하는 파일명을 선택해 다음처럼 추가한다. 아래 변수는 예시 경로이므로 실제 파일명으로 설정한다.

```bash
ADC_SETTINGS="$ADC/adc_settings_ACTUAL.json"
CTRL_SETTINGS="$CTRL/control_settings_ACTUAL.json"
python recordings_to_hdf5_v4.py \
  --adc "$OUT/adc.bin" --control "$OUT/control.bin" \
  --adc-settings "$ADC_SETTINGS" --control-settings "$CTRL_SETTINGS" \
  -o "$BASE/experiment_with_settings.h5"
```

두 옵션은 각각 선택 사항이다. 변환기는 ADC rec_avg, Control rec_avg 및 channel_mask를 일치 검사하지만 동일 설정을 가진 다른 세션까지 자동 식별하지 못한다. JSON 파일의 세션 대응은 사용자가 확인한다. JSON 없이도 이전 데이터 변환 가능하며 `/Settings`는 제공된 경우에만 생성된다.

### 6.2 실제 sample rate를 알고 있을 때

옵션 의미:

| 옵션 | 의미 |
|---|---|
| `--adc-rate-hz` | 평균화 이후 ADC 기록 frame rate |
| `--adc-input-rate-hz` | 평균 이전 ADC 입력 frame rate; 프로그램이 REC_avg로 나눔 |
| `--control-rate-hz` | Control 평균 후 기록 frame rate (`f_control_in / rec_avg`); 입력 rate 아님 |
| `--compression gzip` | 선택적 무손실 압축 (기본 none) |

ADC rate 두 옵션은 서로 배타적이다. Control metadata에 이미 rate가 존재하면 사용자 입력이 충돌할 경우 오류가 발생한다. 아래 값은 셸 변수 예시이며 실제로 검증한 값으로 설정 후 사용한다.

```bash
# 실제 값이 확인된 경우에만 다음 옵션 사용
# ADC_INPUT_RATE=...
# CONTROL_RATE=...
python recordings_to_hdf5_v4.py \
  --adc "$OUT/adc.bin" --control "$OUT/control.bin" \
  --adc-input-rate-hz "$ADC_INPUT_RATE" \
  --control-rate-hz "$CONTROL_RATE" \
  --compression gzip -o "$BASE/experiment_with_rate.h5"
```

현재 명목 저장률은 256 kHz 입력을 가정하여 ADC=256000/ADC REC_avg, Control=256000/Main AVG/Control REC_avg이다. 예: Main AVG 64와 Control REC_avg 32는 125 Hz. 이는 물리 샘플 클럭 실측과 구분한다. 성공 Apply가 없어 Control rate가 null이면 6.1처럼 rate를 임의 지정하지 않고 변환할 수 있다. 변환기는 임의 주파수를 가정하지 않고 `sample_rate_known=False`로 표시하며 `time_s`를 생성하지 않는다. rate를 지정하면 각 그룹의 `time_s = arange(n) / rate`, 첫 저장 frame 기준 상대시간이다. 두 그룹의 상대시간 원점은 서로 같다고 가정하지 않는다. `sample_rate_hz:null`인 기록은 정확한 rate를 별도로 확인하지 않는 한 시간축을 확정하지 않는다.

### 6.3 HDF5 구조 (GUI 14채널 선택 사례)

```text
experiment.h5
  /ADC/
    AI0, AI1, AI2, AI3              int32, 각각 길이 N_A
    sample_index                    uint64, 길이 N_A
    time_s                          float64, 선택 사항
    source_metadata                 원본 key=value 텍스트
  /Control/
    AVG0, AVG1, AVG2, AVG3           int32, 각각 길이 N_C
    AO0, AO1, AO2, AO3               uint16
    AO4, AO5                        uint32 (20-bit valid)
    PID0, PID1, PID2, PID3           int32
    sample_index                    uint64, 길이 N_C
    time_s                          float64, 선택 사항
    source_metadata                 원본 JSON 텍스트
  /Settings/                       선택 사항
    ADC/                           ADC JSON을 제공한 경우
    Control/                       Control JSON을 제공한 경우
      source_json                  원본 설정 JSON 텍스트
      ai_offset_v                  float64[4], 알려진 경우
      ai_offset_counts             int32[4], 알려진 경우
      pid0_json, cordic_json, ao_json
      register_values_u32_json, recording_json
```

Control은 실제 선택 채널만 존재한다. CLI에서 PHASE를 포함해 기록한 경우 PHASE dataset도 생성될 수 있다. 채널 dataset attributes에 ID/valid_bits/source_offset_bytes/units가 저장된다. 그룹 attributes에는 source_sha256, run/session, num_frames, index_end_exclusive, rate 유무와 출처 등, 루트에는 `schema_version=1`, `complete`, `streams_synchronized=False`, pairing 설명이 있다. 각 스트림 group attributes에 `rec_avg`, `recording_settings_present`가 포함된다. Settings 그룹에는 원본 JSON SHA-256, source_file, pairing, 알려진 Vref/Main AVG/설정 상태 등의 attributes가 포함된다. Control start_timestamp는 원본 데몬 시각이며 검증된 공통 하드웨어 시각이 아니다.

## 7. HDF5 내부 검사 및 원본 비교

### 7.1 파일 구조 확인

```bash
python - "$BASE/experiment.h5" <<'PY'
import sys, h5py
with h5py.File(sys.argv[1], 'r') as f:
    print(dict(f.attrs))
    for g in ('ADC', 'Control'):
        if g not in f:
            continue
        print(g, dict(f[g].attrs))
        for name, ds in f[g].items():
            print(f'  {name}: shape={ds.shape}, dtype={ds.dtype}')
PY
```

`complete=True`를 확인한다. `streams_synchronized=False`는 의도적인 정상 표시이다.

### 7.2 모든 채널과 Sample Index를 비교

아래 코드는 두 스트림이 포함된 HDF5의 경우 두 재구성 BIN과 HDF5를 직접 비교한다. 큰 기록에도 사용할 수 있도록 chunk 단위로 읽는다. 이번 실기 결과와 동일한 검증 원리를 사용한 일반화 예시이다.

```bash
python - "$OUT/adc.bin" "$OUT/control.bin" "$BASE/experiment.h5" <<'PY'
from pathlib import Path
import sys, json, numpy as np, h5py
adc, ctrl, h5 = map(Path, sys.argv[1:])
am = dict(line.split('=',1) for line in Path(str(adc)+'.meta').read_text().splitlines() if '=' in line)
cm = json.loads(Path(str(ctrl)+'.meta').read_text())
adt = np.dtype([(f'AI{i}', '<i4') for i in range(4)])
cdt = np.dtype(dict(names=[c['name'] for c in cm['channels']],
                    formats=[c['dtype'] for c in cm['channels']],
                    offsets=[c['offset'] for c in cm['channels']],
                    itemsize=cm['frame_bytes']))
with h5py.File(h5, 'r') as f:
    if not f.attrs['complete']:
        raise ValueError('Incomplete HDF5')
    for name, p, m, dt in [('ADC',adc,am,adt), ('Control',ctrl,cm,cdt)]:
        n, first = int(m['num_frames']), int(m['first_sample_index'])
        if p.stat().st_size != n * dt.itemsize:
            raise ValueError(f'{p}: invalid size')
        data = np.memmap(p, mode='r', dtype=dt, shape=(n,))
        g = f[name]
        for ch in dt.names:
            if g[ch].shape != (n,) or g[ch].dtype != dt.fields[ch][0]:
                raise ValueError(f'{name}/{ch}: shape or dtype mismatch')
        if g['sample_index'].shape != (n,) or g['sample_index'].dtype != np.dtype('<u8'):
            raise ValueError(f'{name}: invalid sample_index shape/dtype')
        for start in range(0,n,65536):
            end = min(start+65536,n)
            for ch in dt.names:
                if not np.array_equal(g[ch][start:end], data[ch][start:end]):
                    raise ValueError(f'{name}/{ch}: mismatch at chunk {start}')
            expected = np.arange(first+start,first+end,dtype=np.uint64)
            if not np.array_equal(g['sample_index'][start:end], expected):
                raise ValueError(f'{name}/sample_index mismatch at chunk {start}')
        for ch in dt.names:
            print(f'{name}/{ch}: OK')
        print(f'{name} sample_index: OK')
print('ALL TESTS PASSED')
PY
```

이 검사는 HDF5 값, 자료형 및 index가 재구성 BIN과 일치하는지 확인한다. 원본 FPGA sample 자체의 무손실이나 ADC/Control 시간 동기화를 검증하지는 않는다.

### 7.3 Python 분석 예시

```python
import h5py
with h5py.File('experiment.h5','r') as f:
    adc0 = f['ADC/AI0'][:]
    adc_idx = f['ADC/sample_index'][:]
    avg0 = f['Control/AVG0'][:]   # 해당 채널이 선택되었을 때
    control_idx = f['Control/sample_index'][:]
    # time_s는 주파수가 알려져 변환된 경우에만 존재
    if 'time_s' in f['ADC']:
        adc_time = f['ADC/time_s'][:]
```

ADC AI는 PL AI Offset 미적용 Full Stream의 PS 평균값, Control AVG는 PL 보정 후 값의 PS 평균이다. 이미 보정된 AVG에 Offset을 다시 차감하지 않는다. AI/AVG의 물리 전압, AO의 물리 출력은 실험별 calibration과 full-scale을 적용해 해석한다. PID 출력은 기록된 signed32 내부 코드이다. HDF5는 이 변환을 강제하지 않고 원본 수치를 보존한다.

## 8. 실제 검증된 2026-12-02 세션 재현

다음 명령은 이전 버전에서 이미 검증된 역사적 기록이다. 이전 도구는 현재 Git 작업 트리에서 제거되었으므로 필요 시 당시 커밋에서 복원한다. 현재 버전의 실행 명령은 2~7절을 사용한다. 이 절의 v1 파일명은 당시 실행 명령 보존용이며 신규 실험의 설치 기준은 아니다. 기존 재구성/HDF5가 존재하면 같은 경로에 다시 생성하지 말고 새 이름을 사용한다. ADC 재구성 v3는 특히 기존 결과를 덮어쓸 수 있다.

```bash
cd /home/coolj
source /mnt/c/Users/coolj/jpark/.pidvenv/bin/activate
BASE=/mnt/c/Users/coolj/jpark/recordings
ADC="$BASE/adc_test"
CTRL="$BASE/control_test"
python3 ad7768_spill_fetch_v1.py "$ADC" --run-id 20261202_063622_1759 --session-id 1
python3 control_spill_fetch_v1.py "$CTRL" --run-id 1796135089487927050_450 --session-id 3
```

ADC 확인 구간:

| 위치 | 시작 | 종료(exclusive) | Frames | Bytes |
|---|---:|---:|---:|---:|
| Live | 7616 | 165568 | 157952 | 2527232 |
| Spill | 165568 | 169536 | 3968 | 63488 |
| 합계 | 7616 | 169536 | 161920 | 2590720 |

Control 확인 구간 (`0xFFCF`, 48B):

| 위치 | 시작 | 종료(exclusive) | Frames | Bytes |
|---|---:|---:|---:|---:|
| Live 1 | 0 | 64512 | 64512 | 3096576 |
| Spill 1 | 64512 | 118912 | 54400 | 2611200 |
| Live 2 | 118912 | 163712 | 44800 | 2150400 |
| Spill 2 | 163712 | 169600 | 5888 | 282624 |
| 합계 | 0 | 169600 | 169600 | 8140800 |

실제 최초 실행 시 ADC 재구성 명령은 `ad7768_reconstruct_v3.py "$ADC" "$ADC/spill" --run-id 20261202_063622_1759 --session-id 1 --strict -o "$ADC/reconstructed_adc.bin"`이었다. 현재 도구로 작업할 때는 위 5.2절의 v6 명령으로 새로운 출력 이름을 사용한다.

Control 실제 최초 재구성 명령:

```bash
python3 control_reconstruct_v1.py "$CTRL" \
  --run-id 1796135089487927050_450 --session-id 3 \
  --strict --expected-end 169600 \
  -o "$CTRL/reconstructed_session3.bin"
```

실제 결과:

```text
Gaps=0, overlaps=0, observed_end=169600
Frames=169600, bytes=8140800
SHA256: 7707603cad6392aa169c6d0dab41c0416193f7a01a3e17b74f5dd6c098cec046
```

변환 실제 최초 명령:

```bash
python recordings_to_hdf5_v1.py \
  --adc "$ADC/reconstructed_adc.bin" \
  --control "$CTRL/reconstructed_session3.bin" \
  -o "$BASE/experiment_test.h5"
```

실제 출력:

```text
ADC: frames=161920, channels=4, index=[7616, 169536), sample_rate_hz=None
Control: frames=169600, channels=14, index=[0, 169600), sample_rate_hz=None
Saved: /mnt/c/Users/coolj/jpark/recordings/experiment_test.h5 (15799528 bytes)
```

18개 신호 dataset 및 두 sample_index 배열의 원본 일치 검사에서 `ALL TESTS PASSED`가 출력되었다. 이 시험에서 ADC의 한 Live 파일은 실제 네트워크 재접속 시점 자체를 입증하지 않으며, Control의 실제 Live→Spill→Live는 확인되었다. ADC와 Control의 index 연속성은 각각의 관측된 범위에 대한 결과이다.

### 8.1 2026-12-07 최신 평균 기록 시험

run_id `1796642979329966714_1393`, session 1/2, mask `0xFFCF`, frame_bytes 48. session1 REC_avg=1은 147008 frames, session2 REC_avg=64는 2308 frames로 기록되었다. 예상 BIN 크기는 각각 7056384 B 및 110784 B이다. `.meta`의 rec_avg와 GUI 설정 JSON 생성까지 확인했다. 해당 두 시험 폴더는 `control_avg1_test`, `control_avg64_test`이다. 12-07 시험은 평균 기록 및 메타 검증이며 당시 v3 Spill 시험은 하지 않았다. 최신 실제 Spill 검증은 다음 절에 기록한다.

### 8.2 2026-12-10 구형 Spill 수동 복구 사례

Windows 비정상 종료 후 구형 Control 세션의 PS Spill 종료 메타가 없는 사례를 수동 복구했다. 실제 원본에서 동일한 연속 64프레임 중복은 발견되지 않았다. 기존 PC 파일 610개는 메타 및 인덱스 기준 연속이었다.

| 항목 | 결과 |
|---|---:|
| PC frames | 4,354,740 |
| PS Spill 완전 프레임 | 1,268,394 |
| Spill 끝 불완전 바이트 | 8 |
| 합친 프레임 | 5,623,134 |
| Frame bytes | 12 |
| 합친 BIN bytes | 67,477,608 |

SHA256: b8a6bb4e97371c7dbe5be295b444d9ae226eb14dce3a10837a336bdc229b266c

이 사례는 기존 PC 끝 뒤에 Spill의 완전 프레임을 이어 붙인 수동 복구이며, 구형 Spill 시작 인덱스가 없어 연결 경계의 무손실을 독립적으로 입증한 것은 아니다. AVG0, AVG1, PID0 세 채널 및 알려진 명목 125 Hz를 사용하여 experiment_session11.h5로 변환하였다. 최신 indexed 포맷은 이러한 경계 추정을 피하기 위해 도입되었다.

### 8.3 2026-12-21 최신 Control Spill 실기 검증

Session 3: run_id=1797839679328870370_21732, session_id=3, frame_bytes=12, rec_avg=32, 선택 채널 AVG0/AVG1/PID0.

| Live/Spill | 시작 | 종료(exclusive) | 처리 |
|---|---:|---:|---|
| Live | 0 | 10100 | 유지 |
| Spill | 10096 | 28456 | 처음 4 frames 제거 |
| Spill | 28456 | 42728 | 유지 |
| Spill | 42728 | 53436 | 유지 |
| Live | 53436 | 63040 | 유지 |
| Spill | 63040 | 63332 | 유지 |

실제 LAN 단절 및 복구 과정에서 PS Spill 4개 회수, 내부 gap=0, overlap=4 frames(48 bytes) 제거. PC 마지막 48 bytes와 첫 Spill 48 bytes를 직접 비교한 결과 동일하였다.

- 복원: 63,332 frames
- SHA256: ded3783461d8714d09dafa23158356dc2551fcdeb566bafa6c0a5f4c44266c02
- HDF5: 1,296,656 bytes, 3채널
- sample_rate_hz: null (Apply 누락으로 명목 rate를 확보하지 못함)

Session 5: 같은 run_id, session_id=5. WSL GUI·Receiver·SSH 프로세스 강제 종료 후 PS가 SPILL 상태를 유지했다. 기존 세션을 Resume하고 정상 Stop한 뒤 복원하였다.

| Live/Spill | 시작 | 종료(exclusive) |
|---|---:|---:|
| Live | 0 | 6909 |
| Live (시작 메타만 있음) | 6909 | 8608 |
| Spill | 8608 | 15808 |
| Spill | 15808 | 22952 |
| Spill | 22952 | 25184 |
| Live | 25184 | 27620 |
| Spill | 27620 | 27752 |

- 복원: 27,752 frames, gap=0, overlap=0
- SHA256: 79ddf73ac3f861f043944b7c39e62c18f6a8daa164f2702c4281ede92827d642
- 명목 sample_rate_hz: 125 Hz 보존

두 시험은 관측된 전체 구간의 연속성을 확인했다. 독립적으로 확정된 보드 최종 인덱스가 없으므로 끝부분 유실까지 증명한 것은 아니다. Session 5는 강제 종료 실험이며 실제 Windows 재부팅 시험이 아니다. 최신 ADC Spill 실기 시험은 사용자 판단으로 생략했다.

## 9. 실험 종료 후 보관 체크리스트

- [ ] ADC 및 Control 기록 정상 종료/보드 STOP 확인
- [ ] 실험별 run/session 대응 기록
- [ ] 모든 Live와 Spill BIN + 시작/종료 META 및 설정 JSON 보관
- [ ] 필요한 Spill을 PC로 회수하고 크기 확인
- [ ] ADC/Control Strict 복구, gap=0 확인, 제거된 overlap 기록 및 필요 시 원본 비교
- [ ] 복구 BIN + META, Control SHA-256 저장
- [ ] HDF5 생성, complete=True, 채널/dtype/index 검사
- [ ] 원본과 HDF5 값 비교
- [ ] 실제 rate 및 calibration, 실험 설정, 사용 프로그램 버전 기록
- [ ] 원본 별도 백업이 확인되기 전 보드 Spill 삭제 금지

Spill 저장 공간 관리 및 삭제는 운용자의 명시적 확인 후 수행한다. 이 문서는 자동 삭제 명령을 제공하지 않는다.

## 10. 근거 및 제한

2026-12-22 기준으로 최신 indexed 파일 및 회수/복원 코드(ad7768_reconstruct_v6.py, control_reconstruct_v4.py, recording_recovery.py, recording_index_common.py, recordings_to_hdf5_v4.py), 이전 문서 및 12-21 사용자 실기 로그에 맞추어 갱신하였다. 현재 Git의 pc/와 ps/ 경로를 기준으로 실행한다.

ADC v9의 최신 실기 Spill 검증과 GUI v9의 저장 경로 자동 복구 실기 재확인은 남아 있다. 하드웨어 실제 sample rate, ADC와 Control의 시간 동기화, 장시간 DMA 무손실 및 저장 장치의 물리적 내구성은 별도 검증 범위이다.

관련 운용 문서: [PC Recording README](../pc/README.md) · [최상위 README](../README.md).
