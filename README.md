# ZedBoard–AD7768-4 FPGA 제어 및 계측 시스템

문서 기준: **2026-12-08** / 최신 실기 검증: 2026-12-07.

이 문서 세트는 기존 12-02 백서·UI·복구 매뉴얼 전체를 최신 AI Offset FPGA 및 Control Recording Averaging 시스템에 맞춰 갱신한 것이다. FPGA bitstream 생성부터 BOOT 배포, PS 서비스, PC GUI, 실험 기록, Spill 및 HDF5까지 전체 운용을 다룬다.

## 문서 구성

| 문서 | 내용 |
|---|---|
| [SYSTEM_WHITEPAPER.md](SYSTEM_WHITEPAPER.md) | 전체 아키텍처, DMA/IIO, 56B ABI, 레지스터, 평균/Offset, PS/PC 기록 설계, 실기 결과, Git 보관 |
| [BUILD_AND_DEPLOY.md](BUILD_AND_DEPLOY.md) | Vivado 2025.2 batch bit/XSA 생성, Bootgen, SSH BOOT 교체, 드라이버/PS 설치와 rollback |
| [UI_USER_MANUAL.md](UI_USER_MANUAL.md) | 환경 설치, GUI v5, AI Offset, PID/AO/CORDIC, 독립 평균/기록, WSL/Windows 저장 경로, 장애 운용 |
| [SPILL_AND_DATA_CONVERSION.md](SPILL_AND_DATA_CONVERSION.md) | 원본/메타데이터, Spill 회수, Strict 복구, 설정 JSON, HDF5 v3 및 검증 |

## 현재 기준 버전

| 계층 | 사용 버전 |
|---|---|
| PL | AI Offset 적용 `BOOT_ai_offset.BIN`, Control 56B, 기존 ADC DMA 유지 |
| Control PS | `control_recordd_v3`, `control_record_client_v2.py`, `control_monitor_client_v1.py` |
| ADC PS | `ad7768_recordd_v6`, `ad7768_stream_client_v4` |
| PC GUI | `PIDctrl_recording_control_v5.py`, `PIDctrl_ai_offset_rec_avg.ui` |
| ADC PC | `ad7768_receiver_v11.py`, `ad7768_spill_fetch_v1.py`, `ad7768_reconstruct_v3.py` |
| Control PC | `control_receiver_v2.py`, `control_spill_fetch_v2.py`, `control_reconstruct_v2.py` |
| 통합 변환 | `recordings_to_hdf5_v3.py` |

## 핵심 설계

- ADC Recording: PL Main AVG와 AI Offset 미적용 Full Stream → PS `REC_avg` → PC Live/PS Spill.
- Control: Main AVG → AI Offset 차감 → CORDIC0/1 및 General PID2/3, Control DMA. CORDIC2 raw 경로 유지.
- Control DMA 56B → PS 단일 IIO owner → 기존 Monitor 및 독립 `Control_REC_avg` 기록 분기.
- ADC와 Control의 기록 평균은 PL 제어 설정과 독립. GUI의 Control 기본 평균은 1.
- REC 시작 시 GUI 설정 JSON 생성. 마지막 성공 GUI APPLY 기준, 변경 이력 제외, hardware readback 및 세션 자동 연결 없음.
- 기존 `.bin.meta` 및 Spill 구조 유지; Control schema 2에 `rec_avg` 추가. HDF5에는 스트림별 데이터와 선택적 Settings를 별도 보존한다.
- AO FPGA 초기 midscale 유지. GUI 물리 범위와 DAC 초기 코드는 구분한다.

## 빠른 실행 (이미 설치된 환경)

WSL Ubuntu:

```bash
cd /home/coolj
source /mnt/c/Users/coolj/jpark/.pidvenv/bin/activate
python PIDctrl_recording_control_v5.py
```

FPGA 수정 후 재빌드할 때는 [빌드 매뉴얼](BUILD_AND_DEPLOY.md) 2~4절의 실제 Windows Vivado/Bootgen batch 명령을 사용한다. `projects/ad7768evb/common/ad7768evb_bd.tcl`은 정상 위치에 배치되어 있는 일반 프로젝트 구성요소이다.

## 검증 상태

| 검증 | 상태 |
|---|---|
| 12-02 기존 버전 ADC/Control 단독·동시 기록, Control Spill, Strict 복구, HDF5 배열 일치 | 실기 완료 |
| 12-07 AI Offset bit/XSA, Timing Closure, BOOT 생성/배포/재부팅 | 실기 완료 |
| AI0 +100000 count Offset | 변화량 -100002.79 count 실측 |
| Control v3 컴파일/서비스 전환, Monitor 56B, GUI v5 | 실기 완료 |
| Control REC_avg 1 / 64, 14채널, rec_avg metadata 및 설정 JSON 생성 | 실기 완료 |
| AI1~3 개별/음수 Offset, 최신 평균의 동일 입력값 직접 비교 | 미실측 |
| v3 동시 기록 | 사용자 판단으로 재시험 생략 |
| 최신 v3 실제 Spill/HDF5 | 미재시험; 과거 실기 결과와 구분 |
| 정확한 하드웨어 sample rate, ADC/Control 동기화, 장시간 DMA 무손실 | 별도 검증 범위 |

실험 중 PL/PS/PC 정상 기능을 불필요하게 변경하지 않는다. 이 문서 세트는 사용자 실기 로그와 제공된 소스를 기반으로 정리한 문서이며 전체 프로젝트 원본 자체를 대체하지 않는다.
