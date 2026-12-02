# Spill 회수, 데이터 재구성 및 HDF5 변환 매뉴얼

기준: 2026-12-02 / ADC v6–v11 / Control v2–v1 / HDF5 converter v1.

관련 문서: [시스템 백서](SYSTEM_WHITEPAPER.md) · [UI 운용 매뉴얼](UI_USER_MANUAL.md)

## 1. 목적 및 데이터 보존 원칙

본 문서는 GUI에서 기록된 Live 세그먼트와 ZedBoard의 Spill 데이터를 회수, 무결성 검사, 시간 순서(각 스트림의 Sample Index 순서)대로 재구성한 후 하나의 HDF5로 변환하는 실제 운용 절차이다.

```mermaid
flowchart LR
    A[PC Live BIN + META] --> R[Strict reconstruct]
    S[ZedBoard Spill BIN + META] --> F[SSH fetch]
    F --> R
    R --> B[Reconstructed BIN + META]
    B --> H[HDF5 변환]
    H --> V[원본 데이터 비교]
```

ADC와 Control은 별도로 회수·복구하고 HDF5 단계에서만 한 파일로 묶는다. 원본과 메타데이터를 삭제하거나 덮어쓰지 않는다. Spill은 기록 중 네트워크 장애뿐 아니라 정상 STOP 과정에서도 생길 수 있으므로 매 실험 후 확인한다. 네트워크 재연결은 Live 기록의 재개이며 과거 Spill이 자동으로 PC에 다운로드되는 것을 의미하지 않는다.

## 2. 준비

모든 명령은 별도 표기가 없으면 **WSL Ubuntu 터미널**에서 실행한다. GUI에서 ADC 및 Control 기록을 정상 종료하고 보드는 전원을 유지한다. 네트워크/SSH 연결, 충분한 PC 저장소 공간을 확인한다.

```bash
cd /home/coolj
source /mnt/c/Users/coolj/jpark/.pidvenv/bin/activate
python -c 'import numpy, h5py; print("OK")'
ssh -o BatchMode=yes ad7768 'echo SSH_OK; df -h /root'
```

필요 시 `python -m pip install numpy h5py`. Spill fetch 및 reconstruct는 표준 라이브러리를 사용하고 HDF5 변환/비교에는 numpy, h5py가 필요하다.

| 프로그램 | 위치 / 역할 |
|---|---|
| `ad7768_spill_fetch_v1.py` | PC, ADC Spill 회수 |
| `ad7768_reconstruct_v3.py` | PC, ADC 재구성 |
| `control_spill_fetch_v1.py` | PC, Control Spill 회수 |
| `control_reconstruct_v1.py` | PC, Control 재구성 |
| `recordings_to_hdf5_v1.py` | PC, 두 Strict 복구 결과 통합 |

### 2.1 작업 경로 설정

아래 일반 예시에서는 새 실험 폴더 `experiment_001` 아래 `adc/`, `control/`을 사용한다고 가정한다. 실제 기록 경로에 맞춰 수정한다. 뒤의 실기 재현 예시는 실제 `adc_test`, `control_test` 경로를 사용한다.

```bash
BASE=/mnt/c/Users/coolj/jpark/recordings/experiment_001
ADC="$BASE/adc"
CTRL="$BASE/control"
OUT="$BASE/reconstructed"
mkdir -p "$OUT"
```

권장 디렉터리:

```text
experiment_001/
  adc/
    record_*.bin
    record_*.bin.meta
    spill/spill_*.bin{,.meta}
  control/
    control_*.bin
    control_*.bin.meta
    spill/spill_control_*.bin{,.meta}
  reconstructed/
    adc.bin
    adc.bin.meta
    control.bin
    control.bin.meta
  experiment.h5
```

ADC reconstruct v3는 출력 파일을 덮어쓸 수 있으며 입력 디렉터리의 모든 `*.meta`를 읽는다. 따라서 **복구 산출물은 입력 디렉터리 밖**에 두는 것이 안전하다. 기존 검증 실험처럼 같은 폴더에 이미 복구 파일이 있으면 재실행 시 명시적으로 원본 `.meta` 파일만 전달한다.

## 3. 메타데이터와 세션 식별

### 3.1 ADC

파일 `record_YYYYMMDD_HHMMSS_NNNN.bin`과 `.bin.meta`, 보드 Spill `spill_YYYYMMDD_HHMMSS_NNNNNN.bin` 및 `.bin.meta`. ADC 메타데이터는 key=value 형식이다.

```ini
run_id=20261202_063622_1759
session_id=1
first_sample_index=7616
num_frames=157952
rec_avg=64
frame_bytes=16
```

데이터는 4 × int32 little endian 순서 AI0, AI1, AI2, AI3이다. 샘플 index는 평균 후 프레임 기준이다.

### 3.2 Control

Live: `control_<run_id>_<session_id>_<first_index:016d>.bin`. Spill: `spill_control_<run_id>_<session_id>_<spill_seq:06d>.bin`. `.bin.meta`는 JSON schema 2이다.

```json
{
  "schema_version": 2,
  "stream_type": "control",
  "kind": "live",
  "run_id": "1796135089487927050_450",
  "session_id": 1,
  "start_timestamp_ns": 1796192912930384664,
  "first_sample_index": 0,
  "num_frames": 37632,
  "frame_bytes": 10,
  "channel_mask": 1089,
  "sample_rate_hz": null,
  "channels": [
    {"id": 4, "name": "AVG0", "dtype": "<i4", "offset": 0, "valid_bits": 32},
    {"id": 10, "name": "AO0", "dtype": "<u2", "offset": 4, "valid_bits": 16},
    {"id": 14, "name": "AO4", "dtype": "<u4", "offset": 6, "valid_bits": 20}
  ]
}
```

위 JSON은 실제 3채널 GUI 시험 결과이다. 데이터는 선택 순서가 아닌 mask 비트의 오름차순으로 압축 저장된다. `channels`의 offset/자료형/유효 비트로 해석해야 한다.

### 3.3 세션 선택

```bash
ls -lh "$ADC" "$CTRL"
for f in "$ADC"/record_*.bin.meta; do echo "$f"; cat "$f"; done
for f in "$CTRL"/control_*.bin.meta; do echo "$f"; cat "$f"; done
```

동일 실험에 해당하는 ADC run/session과 Control run/session을 각각 기록한다. ADC와 Control run ID는 서로 다르며 비교해 같아야 하는 값이 아니다. 파일 timestamp는 보드/PC 시간대 또는 clock 차이가 있을 수 있으므로 run/session 및 실험 기록을 우선한다. `latest` 파일을 자동으로 쌍으로 연결하지 않는다.

구간 표현: `[first_sample_index, first_sample_index + num_frames)`. 마지막 저장 index는 exclusive end - 1이다. 파일 크기 검증 기준은 `num_frames * frame_bytes`.

## 4. Spill 회수

### 4.1 ADC

WSL에서 보드의 기본 위치는 `/root`, Control Spill과 다르다.

```bash
# 아래 값은 실제 선택한 세션으로 변경
ADC_RUN=20261202_063622_1759
ADC_SESSION=1
python3 ad7768_spill_fetch_v1.py "$ADC" \
  --run-id "$ADC_RUN" --session-id "$ADC_SESSION" --dry-run
python3 ad7768_spill_fetch_v1.py "$ADC" \
  --run-id "$ADC_RUN" --session-id "$ADC_SESSION"
```

결과는 `$ADC/spill/`에 저장된다. 동일 run/session 및 rec_avg/frame_bytes와 일치하는 닫힌 Spill을 찾고 데이터 크기·메타데이터 변경 여부를 검사한다. 기존 파일이 동일한 경우 중복 회수를 방지하며 내용 충돌 시 중단한다. 보드 파일을 삭제하지 않는다.

### 4.2 Control

```bash
CTRL_RUN=1796135089487927050_450
CTRL_SESSION=3
python3 control_spill_fetch_v1.py "$CTRL" \
  --run-id "$CTRL_RUN" --session-id "$CTRL_SESSION" --dry-run
python3 control_spill_fetch_v1.py "$CTRL" \
  --run-id "$CTRL_RUN" --session-id "$CTRL_SESSION"
```

기본 원격 경로 `/root/control_spill`, 저장 위치 `$CTRL/spill/`. 선택 mask 및 layout, 세션 정보를 일치시킨다. `Matched`, `fetched`, `already_present` 결과를 확인한다. 두 fetch의 `--host` 기본값은 `ad7768`이고 `--remote-dir`로 보드 위치 변경 가능하다.

`Matched=0`은 해당 조건으로 닫힌 Spill을 발견하지 못했다는 의미이지 전체 무손실을 보장하지 않는다. STOP 확인, 원격 디렉터리, 선택 session 및 파일 최종화 상태를 재확인한다. ADC/Control 모두 해당 PC Live 메타데이터가 있어야 정상적인 회수 대상 선택이 가능하다.

## 5. Strict 재구성

### 5.1 ADC 사전 크기 검증

ADC v3 reconstruct는 파일 크기 차이를 경고한 뒤 계속 처리할 수 있으므로 입력 파일을 먼저 검사한다. 아래 코드는 해당 run/session의 Live/Spill BIN 쌍만 검증한다.

```bash
python3 - "$ADC" "$ADC_RUN" "$ADC_SESSION" <<'PY'
from pathlib import Path
import sys
root, run, session = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
paths = list(root.glob('record_*.bin.meta')) + list((root/'spill').glob('spill_*.bin.meta'))
count = 0
for p in paths:
    m = dict(line.split('=', 1) for line in p.read_text().splitlines() if '=' in line)
    if m['run_id'] != run or int(m['session_id']) != session:
        continue
    expected = int(m['num_frames']) * int(m['frame_bytes'])
    actual = p.with_suffix('').stat().st_size
    if actual != expected:
        raise ValueError(f'{p}: {actual} != {expected}')
    print(p.name, 'OK', actual)
    count += 1
if not count:
    raise ValueError('No selected segments')
PY
```

누락된 `.meta` 또는 `.bin`은 기록 종료 및 원본 보존 상태를 먼저 확인한다. 위 검사는 메타데이터가 존재하는 입력 쌍을 대상으로 한다.

### 5.2 ADC 재구성

입력은 명시적으로 원본 `.meta` glob을 사용한다(Spill이 없으면 배열에 추가하지 않는다). 다음은 Bash 명령이며 복구 파일의 덮어쓰기를 방지하기 위해 출력 파일 존재 여부를 확인한다.

```bash
adc_inputs=("$ADC"/record_*.bin.meta)
if compgen -G "$ADC/spill/spill_*.bin.meta" >/dev/null; then
  adc_inputs+=("$ADC"/spill/spill_*.bin.meta)
fi
if [ -e "$OUT/adc.bin" ] || [ -e "$OUT/adc.bin.meta" ]; then
  echo 'Output exists; choose a new filename.'
else
  python3 ad7768_reconstruct_v3.py "${adc_inputs[@]}" \
    --run-id "$ADC_RUN" --session-id "$ADC_SESSION" --strict \
    -o "$OUT/adc.bin"
fi
```

기대 결과 `gaps: 0`, `overlaps: 0`, `frames written = index span`, `output bytes = frames * 16`. ADC 첫 index는 0이 아닐 수 있고, v3에는 전체 시작/종료 경계를 강제하는 옵션이 없다. 이는 관측된 세그먼트의 연속성을 확인하는 시험이다.

### 5.3 Control 재구성

Control v1은 입력 디렉터리의 Live 및 `spill/`을 자동 검색한다. strict 검증은 항상 수행되며 `--strict`는 호환 옵션이다. `--verify-only`로 파일을 쓰지 않고 먼저 검증할 수 있다.

```bash
python3 control_reconstruct_v1.py "$CTRL" \
  --run-id "$CTRL_RUN" --session-id "$CTRL_SESSION" --verify-only
python3 control_reconstruct_v1.py "$CTRL" \
  --run-id "$CTRL_RUN" --session-id "$CTRL_SESSION" --strict \
  -o "$OUT/control.bin"
```

독립적으로 확인된 보드 최종 exclusive index가 있는 경우 `--expected-end <INDEX>`를 추가한다. 입력 마지막 세그먼트에서 계산한 값만 넘기면 종료 경계 누락을 독립적으로 입증하지 못한다. 생략 시 확인 범위는 마지막 관측 세그먼트까지다.

Control 복구는 첫 index 0, 세션/layout 일치, 파일 크기, 누락/중복 없음 및 선택적 expected-end를 검증하고 바이너리와 JSON metadata, SHA-256을 생성한다. 출력이 이미 있으면 다른 이름을 사용한다. Zero-frame Spill은 실제 데이터가 없는 경우로 처리하며 임의로 프레임을 생성하지 않는다.

### 5.4 오류 발생 시 원칙

- GAP: 누락된 구간의 보드 Spill 또는 PC Live 파일이 있는지 회수 상태를 확인한다.
- OVERLAP: 같은 파일을 중복 입력하지 않았는지 확인한다. ACK 손실 등으로 중복될 가능성도 있으므로 바이트 비교 전 임의 제거하지 않는다.
- Size mismatch: 파일/메타데이터가 완전히 닫혔는지 확인하고 원본에서 다시 회수한다.
- Mixed format/session: 올바른 run/session, mask, REC_avg와 입력 디렉터리를 선택한다.
- Strict 실패 후 임의 zero padding, 시간 보간, index 재작성 또는 non-strict 강행으로 원본을 수정하지 않는다. 원인과 손실 범위를 실험 노트에 남긴다.

## 6. HDF5 통합

### 6.1 기본 변환

```bash
python recordings_to_hdf5_v1.py \
  --adc "$OUT/adc.bin" --control "$OUT/control.bin" \
  -o "$BASE/experiment.h5"
```

입력은 양쪽 Strict 복구 결과 `.bin`과 바로 옆 `.bin.meta`이다. ADC와 Control 파일 모두 필요하다. HDF5 변환기는 ADC gap/overlap/span과 크기를 검사하며 Control schema/layout 및 SHA-256을 검사한다. 원본을 변경하지 않으며 기존 HDF5 파일을 덮어쓰지 않는다.

### 6.2 실제 sample rate를 알고 있을 때

옵션 의미:

| 옵션 | 의미 |
|---|---|
| `--adc-rate-hz` | 평균화 이후 ADC 기록 frame rate |
| `--adc-input-rate-hz` | 평균 이전 ADC 입력 frame rate; 프로그램이 REC_avg로 나눔 |
| `--control-rate-hz` | Control 기록 frame rate |
| `--compression gzip` | 선택적 무손실 압축 (기본 none) |

ADC rate 두 옵션은 서로 배타적이다. Control metadata에 이미 rate가 존재하면 사용자 입력이 충돌할 경우 오류가 발생한다. 아래 값은 셸 변수 예시이며 실제로 검증한 값으로 설정 후 사용한다.

```bash
# 실제 값이 확인된 경우에만 다음 옵션 사용
# ADC_INPUT_RATE=...
# CONTROL_RATE=...
python recordings_to_hdf5_v1.py \
  --adc "$OUT/adc.bin" --control "$OUT/control.bin" \
  --adc-input-rate-hz "$ADC_INPUT_RATE" \
  --control-rate-hz "$CONTROL_RATE" \
  --compression gzip -o "$BASE/experiment_with_rate.h5"
```

rate가 확인되지 않으면 6.1 명령을 사용한다. 변환기는 임의 주파수를 가정하지 않고 `sample_rate_known=False`로 표시하며 `time_s`를 생성하지 않는다. rate를 지정하면 각 그룹의 `time_s = arange(n) / rate`, 첫 저장 frame 기준 상대시간이다. 두 그룹의 상대시간 원점은 서로 같다고 가정하지 않는다.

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
```

Control은 실제 선택 채널만 존재한다. CLI에서 PHASE를 포함해 기록한 경우 PHASE dataset도 생성될 수 있다. 채널 dataset attributes에 ID/valid_bits/source_offset_bytes/units가 저장된다. 그룹 attributes에는 source_sha256, run/session, num_frames, index_end_exclusive, rate 유무와 출처 등, 루트에는 `schema_version=1`, `complete`, `streams_synchronized=False`, pairing 설명이 있다. Control start_timestamp는 원본 데몬 시각이며 검증된 공통 하드웨어 시각이 아니다.

## 7. HDF5 내부 검사 및 원본 비교

### 7.1 파일 구조 확인

```bash
python - "$BASE/experiment.h5" <<'PY'
import sys, h5py
with h5py.File(sys.argv[1], 'r') as f:
    print(dict(f.attrs))
    for g in ('ADC', 'Control'):
        print(g, dict(f[g].attrs))
        for name, ds in f[g].items():
            print(f'  {name}: shape={ds.shape}, dtype={ds.dtype}')
PY
```

`complete=True`를 확인한다. `streams_synchronized=False`는 의도적인 정상 표시이다.

### 7.2 모든 채널과 Sample Index를 비교

아래 코드는 두 재구성 BIN과 HDF5를 직접 비교한다. 큰 기록에도 사용할 수 있도록 chunk 단위로 읽는다. 이번 실기 결과와 동일한 검증 원리를 사용한 일반화 예시이다.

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

AI/AVG의 물리 전압, AO의 물리 출력은 실험별 calibration과 full-scale을 적용해 해석한다. PID 출력은 기록된 signed32 내부 코드이다. HDF5는 이 변환을 강제하지 않고 원본 수치를 보존한다.

## 8. 실제 검증된 2026-12-02 세션 재현

다음 명령은 이미 검증된 기존 시험 세션과 경로를 설명한다. 기존 재구성/HDF5가 존재하면 같은 경로에 다시 생성하지 말고 새 이름을 사용한다. ADC 재구성 v3는 특히 기존 결과를 덮어쓸 수 있다.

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

실제 최초 실행 시 ADC 재구성 명령은 `ad7768_reconstruct_v3.py "$ADC" "$ADC/spill" --run-id 20261202_063622_1759 --session-id 1 --strict -o "$ADC/reconstructed_adc.bin"`이었다. 현재 이 파일이 존재하는 환경에서는 명시적 원본 입력 및 새로운 출력 위치를 사용한다(5.2 참고).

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

## 9. 실험 종료 후 보관 체크리스트

- [ ] ADC 및 Control 기록 정상 종료/보드 STOP 확인
- [ ] 실험별 run/session 대응 기록
- [ ] 모든 Live와 Spill BIN + META 보관
- [ ] 필요한 Spill을 PC로 회수하고 크기 확인
- [ ] ADC/Control Strict 복구, gaps/overlaps=0 확인
- [ ] 복구 BIN + META, Control SHA-256 저장
- [ ] HDF5 생성, complete=True, 채널/dtype/index 검사
- [ ] 원본과 HDF5 값 비교
- [ ] 실제 rate 및 calibration, 실험 설정, 사용 프로그램 버전 기록
- [ ] 원본 별도 백업이 확인되기 전 보드 Spill 삭제 금지

Spill 저장 공간 관리 및 삭제는 운용자의 명시적 확인 후 수행한다. 이 문서는 자동 삭제 명령을 제공하지 않는다.

## 10. 근거 및 제한

실제 ADC v1 fetch / v3 reconstruct, Control v1 fetch / reconstruct 및 HDF5 converter v1의 소스를 기준으로 CLI와 형식을 정리했다. 2026-12-02 실기 결과는 사용자 터미널 출력에 근거한다. 일반화된 폴더 구성/사전 검사/검증 스니펫은 권장 운용 절차이며 기존 실제 기록 파일은 재실행하거나 변경하지 않았다.
