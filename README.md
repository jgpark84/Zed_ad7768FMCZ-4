# ZedBoard–AD7768-4 FPGA 제어 및 계측 시스템

문서 기준: **2026-12-22**
최신 FPGA 실기 검증: 2026-12-07
최신 Control Recording 실기 검증: 2026-12-21

ZedBoard와 AD7768-4를 이용한 실시간 FPGA 기반 계측 및 PID 제어 시스템이다.
ADC/DAC, AI Offset, CORDIC, PID 제어, DMA/IIO Streaming,
독립적인 Recording Averaging, 네트워크 장애 시 PS Spill,
데이터 복원 및 HDF5 변환 기능을 제공한다.

## 1. Repository 구조

| 폴더 | 내용 |
|---|---|
| [fpga/](fpga/) | FPGA RTL, Block Design Tcl, XDC, Vivado 빌드 스크립트 |
| [boot/](boot/) | BOOT 이미지, Bitstream, XSA, Device Tree, Bootgen 자료 |
| [driver/](driver/) | Control IIO 커널 드라이버 및 빌드 자료 |
| [ps/](ps/) | Zynq Linux Recording Daemon, Streaming Client |
| [pc/](pc/) | GUI, 데이터 수신, Spill 회수, 복원, HDF5 변환 |
| [docs/](docs/) | 시스템 설계 및 운용 문서 |

이전 버전은 Git commit history에서 관리하며,
현재 작업 트리에는 최신 운용 버전을 중심으로 보관한다.

## 2. 현재 기준 버전

| 계층 | 버전 |
|---|---|
| PL | AI Offset 적용 BOOT_ai_offset.BIN |
| Control DMA | 56-byte frame |
| IIO Driver | control_iio_stream.ko |
| Control PS | control_recordd_v5 |
| Control Record Client | control_record_client_v3.py |
| Control Monitor | control_monitor_client_v1.py |
| ADC PS | ad7768_recordd_v9 |
| ADC Stream Client | ad7768_stream_client_v4 |
| PC GUI | PIDctrl_recording_control_v9.py |
| Qt UI | PIDctrl_ai_offset_rec_avg.ui |
| ADC Receiver | ad7768_receiver_v14.py |
| Control Receiver | control_receiver_v4.py |
| ADC Spill Fetch | ad7768_spill_fetch_v4.py |
| Control Spill Fetch | control_spill_fetch_v4.py |
| ADC Reconstruction | ad7768_reconstruct_v6.py |
| Control Reconstruction | control_reconstruct_v4.py |
| HDF5 Conversion | recordings_to_hdf5_v4.py |

ADC v9는 보드에서 컴파일 완료했으며,
최신 ADC Spill 실기 시험은 아직 별도로 수행하지 않았다.

## 3. 핵심 시스템 설계

- ADC Recording은 PL Main AVG와 AI Offset이 적용되지 않은 Full Stream을 사용한다.
- Control 경로는 Main AVG, AI Offset, CORDIC 및 PID 연산을 포함한다.
- CORDIC2의 Raw 경로는 유지한다.
- Control DMA는 56-byte frame을 단일 IIO owner를 통해 수신한다.
- Monitor와 Recording은 독립적으로 동작한다.
- ADC REC_avg와 Control REC_avg는 PL 제어용 평균과 독립적이다.
- Control Recording의 기본 평균은 1이다.
- AO의 FPGA 초기 midscale 설정은 유지한다.
- Recording 시작 시 마지막 성공 APPLY 기준의 설정 JSON을 저장한다.
- Recording 중 설정 변경 이력은 기록하지 않는다.

## 4. Recording 및 Spill 개선

2026-12-21 적용된 개선 사항:

- PC Live 및 PS Spill 모두 프레임 인덱스 기반 파일명 사용.
- PC와 PS의 파일 분할은 독립적으로 수행.
- PS는 정상 전송 중 전체 데이터를 중복 저장하지 않고
  Spill이 필요한 데이터만 저장.
- 파일 생성 시 .bin.start.meta 즉시 생성.
- 파일 종료 시 최종 .bin.meta 독립 생성.
- Recording 상태 확인 및 기존 세션 Resume 지원.
- 네트워크 복구 후 Monitor Streaming 자동 재연결.
- Strict Reconstruction을 통한 인덱스 공백 및 중복 검사.
- HDF5에 채널 정보, 기록 평균, sample rate 및 설정 JSON 보존.

PC 프로그램이 비정상 종료되어 종료 메타가 생성되지 않은 경우에도
시작 메타와 실제 파일 크기를 이용하여 완전한 프레임을 복구할 수 있다.

GUI v9에는 기존 세션의 저장 폴더를 자동으로 찾기 위한
로컬 경로 관리 기능이 추가되었다.

## 5. GUI 실행

기존 WSL Ubuntu 환경:

    cd ~/git_work/Zed_ad7768FMCZ-4/pc
    source /mnt/c/Users/coolj/jpark/.pidvenv/bin/activate
    python PIDctrl_recording_control_v9.py

GUI, Qt UI, Receiver 및 공통 Python 모듈은
pc/ 폴더에 함께 배치한다.

PC에서 Windows 폴더에 데이터를 저장하는 경우 예:

    /mnt/c/Users/coolj/jpark/recordings

## 6. FPGA 빌드 및 BOOT 생성

Vivado 2025.2 및 기존 ADI HDL 환경을 사용한다.

Repository의 fpga/ad7768evb/는 ADI HDL 프로젝트에
배치하기 위한 소스이다.

실제 작업 경로:

    C:\hdl_clean\projects\ad7768evb\common
    C:\hdl_clean\projects\ad7768evb\zed

common/ad7768evb_bd.tcl은 필수 빌드 구성요소이며
common과 zed의 상대경로를 유지한다.

Vivado Batch 실행:

    cd /mnt/c/hdl_clean/projects/ad7768evb/zed
    cmd.exe /C 'cd /d C:\hdl_clean\projects\ad7768evb\zed && C:\AMDesignTools\2025.2\Vivado\bin\vivado.bat -mode batch -source run_vivado_2025.tcl'

주요 생성 파일:

    ad7768evb_zed.runs/impl_1/system_top.bit
    ad7768evb_zed.sdk/system_top.xsa
    timing_impl.log

Bootgen에는 FSBL, Bitstream, U-Boot 및 BIF를 사용한다.
현재 검증된 배포 파일은 boot/에 보관한다.

- BOOT_ai_offset.BIN
- system_top_ai_offset.bit
- system_top.xsa
- devicetree.dtb
- devicetree.dts
- fsbl.elf
- u-boot_zynq_zed.elf
- boot_ai_offset.bif

2026-12-22 확인 결과, 저장소의 BOOT 이미지와 DTB는
보드에 배치된 파일과 SHA256이 일치한다.
Bitstream 및 XSA도 최신 Vivado 빌드 산출물과 일치한다.

Spill 개선은 PS/PC 소프트웨어 변경이며
FPGA 재빌드나 BOOT 이미지 교체가 필요하지 않다.

## 7. 실기 검증 상태

| 검증 항목 | 결과 |
|---|---|
| FPGA Bitstream/XSA 생성 및 BOOT 배포 | 완료 |
| FPGA Setup WNS | +0.340 ns |
| FPGA Hold WHS | +0.014 ns |
| AI0 Offset +100000 count | -100002.79 count 실측 |
| Control 56-byte Monitor | 정상 |
| Control REC_avg 1 / 64 | 정상 |
| 시작 및 종료 메타데이터 생성 | 정상 |
| PC Recording 파일 분할 | 정상 |
| 네트워크 단절 시 PS Spill 분할 | 정상 |
| 네트워크 복구 후 Monitor 재연결 | 정상 |
| Control Session 3 복원 | 63332 frames, 내부 gap 0 |
| Session 3 중복 제거 | 4 frames, 데이터 동일 확인 |
| GUI/Receiver 강제 종료 후 Resume | 정상 |
| Control Session 5 복원 | 27752 frames, 내부 gap 0 |
| HDF5 변환 | 정상 |
| GUI v9 저장 경로 자동 복구 | 실기 재확인 필요 |
| 최신 ADC Spill | 별도 실기 시험 생략 |

최종 보드 프레임 인덱스가 별도로 확보되지 않은 세션은
복원된 구간의 연속성과 세션 끝부분의 무손실 여부를 구분한다.

정확한 하드웨어 sample rate, ADC/Control 시간 동기화,
장시간 DMA 무손실 여부는 별도 검증 범위이다.

## 8. 상세 문서

| 문서 | 내용 |
|---|---|
| [SYSTEM_WHITEPAPER.md](docs/SYSTEM_WHITEPAPER.md) | 전체 아키텍처, 레지스터, FPGA 및 PS/PC 설계 |
| [BUILD_AND_DEPLOY.md](docs/BUILD_AND_DEPLOY.md) | Vivado, Bootgen, BOOT 배포 및 서비스 설치 |
| [UI_USER_MANUAL.md](docs/UI_USER_MANUAL.md) | GUI 사용법, PID/AO, AI Offset, 기록 설정 |
| [SPILL_AND_DATA_CONVERSION.md](docs/SPILL_AND_DATA_CONVERSION.md) | Spill 회수, 복원 및 HDF5 |
| [PC Recording README](pc/README.md) | Recording 및 Spill 업그레이드 |
| [IIO Driver Build Guide](driver/IIOdriver/control_iio_stream_driver_build_guide.md) | 커널 드라이버 빌드 |
