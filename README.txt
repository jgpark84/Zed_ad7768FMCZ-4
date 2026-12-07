Control recording averaging upgrade
===================================
Board: control_recordd_v3.c, control_record_client_v2.py
PC: PIDctrl_recording_control_v5.py, PIDctrl_ai_offset_rec_avg.ui,
    control_receiver_v2.py, control_reconstruct_v2.py,
    control_spill_fetch_v2.py, recordings_to_hdf5_v3.py

Use the existing ADC receiver and tools unchanged. No FPGA/BOOT changes.
Control REC avg is independent of Main AVG and ADC REC_avg. Default 1;
GUI choices 1,2,4,...,1024. Non-overlapping block mean of integer codes,
64-bit sums, integer division toward zero. Partial final block discarded;
accumulator survives a network disconnect. PHASE channels (not in the GUI)
are permitted only at avg=1. Data layout and schema_version=2 unchanged;
rec_avg added to live/spill metadata and reconstructed metadata, HDF5 attr.
Older metadata without rec_avg is treated as 1 by new reconstruction and
converter. Use v2 reconstruction and spill fetch together for new data.
Sample index counts stored averaged frames, not input frames.
Sample rate remains unknown unless provided; --control-rate-hz is output
rate after averaging, not input rate. Settings JSON pairing is manual.

Before updating board: stop recordings and close GUI. Verify service
ExecStart with systemctl cat control-stream.service. Build new daemon on
board and use systemd override ExecStart=/root/control_recordd_v3 (clear
old ExecStart first); leave original executable in place for rollback.
Reopen GUI after service restart. Start with avg=1 then test avg=64.
Do not launch two IIO owners. Board/GUI actual operation and sustained
performance have not been tested in this environment.
