#!/usr/bin/env python3
import os
import sys
import time
import math
import subprocess
import select
import threading
import signal
import queue
import json
import copy
import uuid
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from collections import deque
from recording_index_common import session_name, read_segment_meta

import numpy as np
import pyqtgraph as pg

from PySide6.QtCore import QFile, QTimer
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import QApplication, QVBoxLayout, QPushButton, QLabel, QMessageBox, QToolBar, QFileDialog


# =============================================================================
# Board / FPGA constants
# =============================================================================

SSH_HOST = "ad7768"
REMOTE_STREAM_CMD = "python3 /root/control_monitor_client_v1.py"

# Raw recording path is independent of the control stream.
REMOTE_RECORD_DAEMON = "/root/ad7768_recordd_v9"
REMOTE_RECORD_CLIENT = "/root/ad7768_stream_client_v4"
RECORD_RING_FRAMES = 4096
RECORD_SPILL_DIR = "/root"
RECORD_SEGMENT_SECONDS = 60

# Control recording uses the separate, already-running control_recordd_v5.
CONTROL_RECORD_RECEIVER = "control_receiver_v4.py"
CONTROL_RECORD_CHANNELS = (
    ("AVG0", 0), ("AVG1", 1), ("AVG2", 2), ("AVG3", 3),
    # PHASE0/1 occupy bits 4/5 but are intentionally not recording UI options.
    ("AO0", 6), ("AO1", 7), ("AO2", 8), ("AO3", 9),
    ("AO4", 10), ("AO5", 11),
    ("PID0", 12), ("PID1", 13), ("PID2", 14), ("PID3", 15),
)

BASE = 0x43C10000

REG_AVG_SHIFT = BASE + 0x014
REG_AI_OFFSETS = tuple(BASE + 0x030 + 4 * ch for ch in range(4))

CORDIC_REGS = {
    0: (BASE + 0x018, BASE + 0x01C),  # CORDIC0 X/Y
    1: (BASE + 0x020, BASE + 0x024),  # CORDIC1 X/Y
    2: (BASE + 0x028, BASE + 0x02C),  # CORDIC2 X/Y
}

PID0_BASE = BASE + 0x040
PID_CTRL      = PID0_BASE + 0x00
PID_INPUT_SEL = PID0_BASE + 0x04
PID_SETPOINT  = PID0_BASE + 0x10
PID_KP        = PID0_BASE + 0x14
PID_KI        = PID0_BASE + 0x18
PID_KD        = PID0_BASE + 0x1C
PID_OUT_MIN   = PID0_BASE + 0x20
PID_OUT_MAX   = PID0_BASE + 0x24

AO_BASE = [
    BASE + 0x140,
    BASE + 0x160,
    BASE + 0x180,
    BASE + 0x1A0,
]

# CN0531 / AD5791: two extra 20-bit DAC channels in the 56-byte control stream.
AO20_BASE = [BASE + 0x1D0, BASE + 0x1E8]
AO_REG_BASES = AO_BASE + AO20_BASE

REG_APPLY = BASE + 0x1C0

# AO block offsets
AO_SOURCE = 0x00
AO_MANUAL = 0x04
AO_GAIN   = 0x08
AO_OFFSET = 0x0C
AO_MIN    = 0x10
AO_MAX    = 0x14

# Both AO scalers perform: (source * gain >> 16) + offset.
# Manual is already a DAC code, so pass it through with Q16.16 unity.
# For signed32 PID sources, scale the full PID range into the selected
# DAC resolution: /65536 for 16-bit AO, /4096 for 20-bit AO.
AO_GAIN_MANUAL = 0x00010000
AO_GAIN_PID = 1
AO20_GAIN_PID = 16

# No dedicated DAC-code limit widgets currently exist in the UI.
FIXED_AO_MIN = 0
FIXED_AO_MAX = 0xFFFF
FIXED_AO20_MAX = 0xFFFFF

FRAME_BYTES = 56

CONTROL_DTYPE = np.dtype([
    ("avg0",   "<i4"),
    ("avg1",   "<i4"),
    ("avg2",   "<i4"),
    ("avg3",   "<i4"),
    ("phase0", "<i4"),
    ("phase1", "<i4"),
    ("ao0",    "<u2"),
    ("ao1",    "<u2"),
    ("ao2",    "<u2"),
    ("ao3",    "<u2"),
    ("ao4",    "<u4"),  # 20-bit DAC code, 32-bit IIO storage
    ("ao5",    "<u4"),
    ("pid0",   "<i4"),
    ("pid1",   "<i4"),
    ("pid2",   "<i4"),
    ("pid3",   "<i4"),
])
assert CONTROL_DTYPE.itemsize == FRAME_BYTES, "Control IIO frame layout mismatch"

BAM_TO_RAD = 2.0 * np.pi / (2 ** 32)
RAD_TO_BAM = (2 ** 32) / (2.0 * np.pi)

GUI_UPDATE_MS = 33
PHASE_HISTORY_SAMPLES = 10000


# =============================================================================
# Utility conversion
# =============================================================================

def u32(value: int) -> int:
    """Return value as a 32-bit two's-complement unsigned integer."""
    return int(value) & 0xFFFFFFFF


def signed32(value):
    value = u32(value)
    return value - (1 << 32) if value & (1 << 31) else value


def q16_16(value: float) -> int:
    """Floating-point coefficient -> signed Q16.16 register bit pattern."""
    raw = int(round(float(value) * 65536.0))
    if raw < -0x80000000 or raw > 0x7FFFFFFF:
        raise ValueError("Q16.16 value is outside signed32 range")
    return u32(raw)


def rad_to_bam32(rad: float) -> int:
    """
    Radians -> signed32 BAM bit pattern.
    Phase wraps naturally to [-pi, pi).
    """
    wrapped = (float(rad) + math.pi) % (2.0 * math.pi) - math.pi
    signed = int(round(wrapped * RAD_TO_BAM))
    if signed >= 2**31:
        signed -= 2**32
    if signed < -(2**31):
        signed += 2**32
    return u32(signed)


def wrapped_phase_error(setpoint_rad, phase_rad):
    return (setpoint_rad - phase_rad + np.pi) % (2.0 * np.pi) - np.pi


# =============================================================================
# GUI physical-unit conversion
# =============================================================================

ADC_COUNTS_FULL_SCALE = float(2 ** 23)  # signed 24-bit ADC positive full-scale code
DAC_CODE_MAX = FIXED_AO_MAX  # existing AO0..AO3 monitoring is 16-bit

def adc_counts_to_physical(counts, vref):
    """Signed ADC counts -> volts, with AIVref interpreted as +full-scale volts."""
    return np.asarray(counts, dtype=np.float64) * (float(vref) / ADC_COUNTS_FULL_SCALE)

def ai_offset_volts_to_reg(value, vref):
    """Physical DC offset in V -> signed32 ADC-count register bit pattern."""
    value, vref = float(value), float(vref)
    if not math.isfinite(value) or not math.isfinite(vref) or vref <= 0:
        raise ValueError("AI Offset requires finite values and positive AI Vref")
    counts = int(round(value * ADC_COUNTS_FULL_SCALE / vref))
    if not -0x80000000 <= counts <= 0x7FFFFFFF:
        raise ValueError("AI Offset is outside signed32 ADC-count range")
    return u32(counts)


def ao_abs_to_cts(value, out_min, out_max, code_max=DAC_CODE_MAX):
    """Physical AO value -> 16-bit or 20-bit unsigned DAC code."""
    lo = float(out_min)
    hi = float(out_max)
    if not hi > lo:
        raise ValueError("AO physical max must be greater than min")
    code = int(round((float(value) - lo) * code_max / (hi - lo)))
    return max(0, min(code_max, code))

def ao_cts_to_abs(code, out_min, out_max, code_max=DAC_CODE_MAX):
    """Unsigned 16- or 20-bit DAC monitor code -> physical AO value."""
    lo = float(out_min)
    hi = float(out_max)
    if not hi > lo:
        return float('nan')
    return lo + float(code) * (hi - lo) / code_max

def pid_limit_from_ao_code(code, center_code, gain_raw=AO_GAIN_PID):
    """AO code limit -> saturated signed32 PID limit for selected gain.

    ao_scaler: DAC_code = (PID * gain_raw >> 16) + center_code.
    AO0..AO3 gain_raw=1; AO4/AO5 gain_raw=16.
    """
    raw = (int(code) - int(center_code)) * (65536 // gain_raw)
    return max(-2147483648, min(2147483647, raw))


# =============================================================================
# Persistent SSH control stream
# =============================================================================

class SSHControlStream:
    """Live monitor only: reconnect independently of recording receivers."""

    def __init__(self, host=SSH_HOST,
                 remote_command=REMOTE_STREAM_CMD,
                 max_pc_backlog_bytes=FRAME_BYTES * 262144,
                 reconnect_seconds=2.0, no_data_seconds=12.0):
        self.host = host
        self.remote_command = remote_command
        self.max_pc_backlog_bytes = max_pc_backlog_bytes
        self.reconnect_seconds = reconnect_seconds
        self.no_data_seconds = no_data_seconds

        self.proc = None
        self.thread = None
        self.running = False
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._buffer = bytearray()
        self._generation = 0
        self._state = "STOPPED"

    def start(self):
        if self.thread is not None and self.thread.is_alive():
            return
        self._stop_event.clear()
        with self._lock:
            self.running = True
            self._state = "CONNECTING"
            self._buffer.clear()
        self.thread = threading.Thread(target=self._reader_loop, daemon=True)
        self.thread.start()

    @staticmethod
    def _close_process(proc):
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired) as exc:
            print("Monitor SSH cleanup:", exc, file=sys.stderr, flush=True)
        finally:
            if proc.stdout is not None:
                proc.stdout.close()

    def _reader_loop(self):
        try:
            while not self._stop_event.is_set():
                proc = None
                remainder = bytearray()
                try:
                    proc = subprocess.Popen(
                        ["ssh", "-T", "-o", "BatchMode=yes",
                         "-o", "ConnectTimeout=5",
                         "-o", "ServerAliveInterval=3",
                         "-o", "ServerAliveCountMax=2",
                         self.host, self.remote_command],
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=None, bufsize=0)
                    with self._lock:
                        self.proc = proc
                    fd = proc.stdout.fileno()
                    last_frame = time.monotonic()
                    connected = False

                    while not self._stop_event.is_set():
                        if time.monotonic() - last_frame >= self.no_data_seconds:
                            raise TimeoutError("No complete monitor frames")
                        if not select.select([fd], [], [], 0.25)[0]:
                            continue
                        data = os.read(fd, 128 * 1024)
                        if not data:
                            raise EOFError("Monitor SSH stream closed")
                        remainder.extend(data)
                        usable = (len(remainder) // FRAME_BYTES) * FRAME_BYTES
                        if usable == 0:
                            continue

                        aligned = bytes(remainder[:usable])
                        del remainder[:usable]
                        last_frame = time.monotonic()

                        with self._lock:
                            if not connected:
                                self._generation += 1
                                self._state = "LIVE"
                                connected = True
                                print("Monitor connected", flush=True)
                            self._buffer.extend(aligned)
                            excess = len(self._buffer) - self.max_pc_backlog_bytes
                            if excess > 0:
                                drop = ((excess + FRAME_BYTES - 1) // FRAME_BYTES) * FRAME_BYTES
                                del self._buffer[:drop]

                except (OSError, EOFError) as exc:
                    if not self._stop_event.is_set():
                        print(f"Monitor disconnected: {exc}; reconnecting...",
                              file=sys.stderr, flush=True)
                finally:
                    # Never combine partial bytes or queued monitor frames
                    # from different SSH streams.
                    with self._lock:
                        self._buffer.clear()
                        self._state = ("STOPPED" if self._stop_event.is_set()
                                       else "RECONNECTING")
                    self._close_process(proc)
                    with self._lock:
                        self.proc = None

                if self._stop_event.wait(self.reconnect_seconds):
                    break
        finally:
            with self._lock:
                self.running = False
                self._state = "STOPPED"
                self._buffer.clear()

    def take_all(self):
        # Snapshot the data and its connection identity atomically.
        with self._lock:
            raw = bytes(self._buffer)
            self._buffer.clear()
            generation = self._generation
            state = self._state
        frames = np.frombuffer(raw, dtype=CONTROL_DTYPE).copy()
        return frames, generation, state

    def stop(self):
        self._stop_event.set()
        # Wake a waiting SSH reader. The worker owns process cleanup.
        with self._lock:
            proc = self.proc
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except OSError:
                pass
        if self.thread is not None:
            self.thread.join(timeout=3.0)
            if self.thread.is_alive():
                with self._lock:
                    proc = self.proc
                if proc is not None:
                    try:
                        if proc.poll() is None:
                            proc.kill()
                    except OSError:
                        pass
                self.thread.join(timeout=2.0)
            if not self.thread.is_alive():
                self.thread = None


# =============================================================================
# Remote AXI register writes
# =============================================================================

def devmem_command(address, value):
    return f"busybox devmem 0x{address:08X} 32 0x{u32(value):08X}"


def ssh_write_registers(writes):
    """
    Perform infrequent configuration writes over a separate SSH command.
    Streaming remains on its own persistent SSH connection.
    """
    commands = [devmem_command(addr, val) for addr, val in writes]
    remote = " && ".join(commands)

    result = subprocess.run(
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", SSH_HOST, remote],
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(f"SSH register write failed: return code {result.returncode}")


# =============================================================================
# GUI
# =============================================================================

class ResumePathStore:
    """Local-only route metadata for the last recording of each stream.

    Save a pending folder before launch. Bind it to a session only after an
    indexed segment sidecar matches the board, or after explicit user choice.
    A crash before that binding can still be recovered from the pending folder
    and its .start.meta. No data payloads, recursive search, or periodic writes.
    """

    def __init__(self, host=SSH_HOST, root=None):
        self.host = host
        self.root = Path(root) if root is not None else (
            Path.home() / ".local" / "state" / "ad7768" / "recording_paths")

    def _file(self, stream):
        if stream not in ("adc", "control"):
            raise ValueError("Unknown recording stream")
        return self.root / f"{stream}.json"

    @staticmethod
    def identity(stream, session):
        session_name(stream, session["run_id"], session["session_id"])
        keys = ("run_id", "session_id", "rec_avg", "frame_bytes")
        if stream == "control":
            keys += ("start_timestamp_ns", "channel_mask", "channels")
        return {key: session[key] for key in keys}

    def _load(self, stream):
        try:
            data = json.loads(self._file(stream).read_text(encoding="utf-8"))
            if (data.get("schema_version") == 1 and
                    data.get("host") == self.host and data.get("stream") == stream and
                    isinstance(data.get("output_dir"), str) and
                    Path(data["output_dir"]).is_absolute()):
                return data
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return None

    def remember(self, stream, directory, session=None):
        """Atomically persist a route. Failure must not interrupt recording."""
        tmp = None
        try:
            folder = Path(directory).expanduser().resolve(strict=True)
            if not folder.is_dir():
                raise ValueError("Recording folder is not a directory")
            record = dict(schema_version=1, host=self.host, stream=stream,
                          output_dir=str(folder),
                          session=None if session is None else self.identity(stream, session))
            if self._load(stream) == record:
                return True
            target = self._file(stream)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp",
                                      dir=target.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(record, f, indent=2, allow_nan=False)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, target)
            dfd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
            return True
        except (OSError, ValueError, TypeError, KeyError) as exc:
            print(f"WARNING: could not save {stream} resume folder: {exc}",
                  file=sys.stderr, flush=True)
            return False
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass

    def matches(self, stream, directory, session):
        """Inspect only sidecars for the exact active run/session in one folder."""
        try:
            identity = self.identity(stream, session)
            folder = Path(directory).expanduser()
            if not folder.is_dir():
                return False
            prefix = "control_idx" if stream == "control" else "record_idx"
            stem = f"{prefix}_{identity['run_id']}_{identity['session_id']}_"
            for suffix, initial in ((".start.meta", True), (".meta", False)):
                for meta in folder.glob(stem + "*.bin" + suffix):
                    data = meta.with_name(meta.name[:-len(suffix)])
                    if not data.is_file():
                        continue
                    try:
                        m = read_segment_meta(stream, meta.read_bytes(), data.name, initial)
                        if (self.identity(stream, m) == identity and
                                (m.get("sample_rate_hz") is None or
                                 session.get("sample_rate_hz") is None or
                                 m["sample_rate_hz"] == session["sample_rate_hz"])):
                            return True
                    except (OSError, ValueError, KeyError, TypeError, AttributeError):
                        continue
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return False

    def resolve(self, stream, session):
        """Confirm the saved folder using an indexed sidecar for this session."""
        try:
            identity = self.identity(stream, session)
            record = self._load(stream)
            if record is None:
                return None
            folder = Path(record["output_dir"])
            if not folder.is_dir():
                return None
            if self.matches(stream, folder, session):
                if record.get("session") != identity:
                    self.remember(stream, folder, session)
                return folder
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None


class PIDControllerGUI:
    def __init__(self, ui_path):
        loader = QUiLoader()
        ui_file = QFile(ui_path)

        if not ui_file.open(QFile.ReadOnly):
            raise RuntimeError(f"Could not open UI file: {ui_path}")

        self.window = loader.load(ui_file)
        ui_file.close()

        if self.window is None:
            raise RuntimeError("Qt Designer UI load failed")

        # ---------------------------------------------------------------------
        # Runtime widget setup
        # ---------------------------------------------------------------------

        # Startup defaults: main FPGA average selection (not REC_avg).
        # ComboBox indices encode REG_AVG_SHIFT; 64 avg corresponds to 6.
        self.window.comboBox.setCurrentIndex(6)

        # PID Enable is used as a toggle state, but application happens only
        # when Apply is pressed.
        self.window.PIDON.setCheckable(True)
        self.window.PIDON.setChecked(False)
        self._update_pid_button_text()

        # Setpoint is interpreted as radians for PID0 phase mode.
        self.window.Setpoint.setRange(-math.pi, math.pi)
        self.window.Setpoint.setDecimals(6)
        self.window.Setpoint.setSingleStep(0.01)

        # PID coefficients are entered as real numbers and converted to Q16.16.
        for w in (self.window.PIDKp, self.window.PIDKi, self.window.PIDKd):
            w.setRange(-32768.0, 32767.999984)
            w.setDecimals(6)
            w.setSingleStep(0.01)

        # AO physical calibration / command values.
        # PIDoutmin/PIDoutmax are used as the physical full-scale endpoints
        # for the selected AO channel. AOmanual and AOoffset are entered in
        # the same physical unit (normally volts).
        for w in (self.window.PIDoutmin, self.window.PIDoutmax,
                  self.window.AOmanual, self.window.AOoffset):
            w.setRange(-1.0e9, 1.0e9)
            w.setDecimals(6)
            w.setSingleStep(0.1)

        # User-selected startup defaults for AO physical full-scale endpoints.
        # These are UI values; register writes still require Apply.
        self.window.PIDoutmin.setValue(0.0)
        self.window.PIDoutmax.setValue(5.0)

        # AI Vref: current UI used AIVrev by mistake; accept either spelling.
        self.ai_vref_widget = getattr(self.window, "AIVref", None)
        if self.ai_vref_widget is None:
            self.ai_vref_widget = getattr(self.window, "AIVrev", None)
        if self.ai_vref_widget is not None:
            self.ai_vref_widget.setRange(1.0e-9, 1.0e9)
            self.ai_vref_widget.setDecimals(6)
            self.ai_vref_widget.setSingleStep(0.1)
            self.ai_vref_widget.setValue(4.0)
            self.ai_vref_widget.setToolTip(
                "ADC +full-scale voltage: +2^23 counts corresponds to +Vref"
            )

        # AI offsets are independent per channel and share the existing APPLY.
        # The FPGA subtracts these values after AVG; do not subtract in the GUI.
        self.ai_offset_widgets = tuple(
            getattr(self.window, f"AIoffset{ch}") for ch in range(4)
        )
        for w in self.ai_offset_widgets:
            w.setRange(-1000.0, 1000.0)
            w.setDecimals(6)
            w.setSingleStep(0.001)
            w.setValue(0.0)
            w.setToolTip("DC offset in V to subtract from AVG; takes effect on Apply")

        # Clarify the physical-unit meaning of the existing controls.
        try:
            self.window.label_17.setText("AO min")
            self.window.label_18.setText("AO max")
            self.window.label_20.setText("AO center/offset")
            self.window.label_6.setText("AO manual")
            self.window.label_26.setText("AI Vref")
        except Exception:
            pass

        # AO gain is selected internally to preserve the existing controls.
        self.window.AOgain.setEnabled(False)
        self.window.AOgain.setToolTip(
            "Automatic: Manual=1.0; PID=raw 1 (16-bit) or raw 16 (20-bit)"
        )

        # Current control DMA contains phase0/phase1 but not phase2.
        # CORDIC2 can still be configured; live phase plot is unavailable.
        self.window.statusbar.showMessage("Starting control stream...")

        # PIDOdis shows the selected AO0..AO5 monitor code converted to
        # physical units. The 56-byte stream also includes PID0..PID3.
        try:
            self.window.label.setText("AO OUT")
        except Exception:
            pass

        self.window.PIDoutdis.setRange(0, FIXED_AO_MAX)
        self.window.AOsel.currentIndexChanged.connect(self._update_ao_monitor)
        self._update_ao_monitor(self.window.AOsel.currentIndex())

        # Looptime display is GUI refresh timing, not FPGA loop time.
        try:
            self.window.label_11.setText("GUI dt (ms)")
        except Exception:
            pass

        # ---------------------------------------------------------------------
        # pyqtgraph widgets inserted into the two Designer QFrames
        # ---------------------------------------------------------------------

        self.iq_plot = pg.PlotWidget()
        iq_layout = QVBoxLayout(self.window.IQgraph)
        iq_layout.setContentsMargins(0, 0, 0, 0)
        iq_layout.addWidget(self.iq_plot)

        self.iq_plot.setLabel("bottom", "I", units="V")
        self.iq_plot.setLabel("left", "Q", units="V")
        self.iq_plot.showGrid(x=True, y=True, alpha=0.2)
        self.iq_plot.setAspectLocked(False)
        self.iq_curve = self.iq_plot.plot()

        # Fixed Lissajous display range, in volts. No auto-range or mouse zoom.
        iq_item = self.iq_plot.getPlotItem()
        iq_view = iq_item.getViewBox()
        iq_view.disableAutoRange()
        iq_view.setRange(xRange=(-4.0, 4.0), yRange=(-4.0, 4.0), padding=0)
        iq_view.setMouseEnabled(x=False, y=False)
        iq_item.setMenuEnabled(False)
        iq_item.hideButtons()

        self.phase_plot = pg.PlotWidget()
        phase_layout = QVBoxLayout(self.window.Phasechart)
        phase_layout.setContentsMargins(0, 0, 0, 0)
        phase_layout.addWidget(self.phase_plot)

        self.phase_plot.setLabel("bottom", "Sample")
        self.phase_plot.setLabel("left", "Phase", units="rad")
        self.phase_plot.showGrid(x=True, y=True, alpha=0.2)
        self.phase_curve = self.phase_plot.plot()

        self.phase_history = deque(maxlen=PHASE_HISTORY_SAMPLES)

        # ---------------------------------------------------------------------
        # Non-blocking command worker state
        # ---------------------------------------------------------------------

        self.command_results = queue.Queue()
        self.command_busy = False
        # Only successfully acknowledged GUI APPLYs are known; never infer board defaults.
        self.applied_registers = {}
        self.applied_ai = None
        self.applied_ao = {}
        self.last_apply_utc = None
        self.settings_uncertain = False

        # ---------------------------------------------------------------------
        # Signals
        # ---------------------------------------------------------------------

        self.window.PIDON.clicked.connect(self._update_pid_button_text)
        self.window.apply.clicked.connect(self.apply_settings)
        self.window.PIDreset.clicked.connect(self.reset_pid)
        self.window.LoadRms.clicked.connect(self.load_rms)

        # Raw DMA recording is independent of the control/monitor stream.
        # Each REC start restarts the board recorder daemon using the currently
        # selected REC_avg, then launches the PC receiver as a separate process.
        self.record_proc = None
        self.record_transition = False
        self.record_results = queue.Queue()
        self.window.pushButton.setEnabled(True)
        self.window.pushButton.setCheckable(False)
        self.window.pushButton.setText("REC Start")
        self.window.pushButton.setToolTip(
            "Start/stop raw-DMA recording. REC_avg is applied only when recording starts."
        )
        self.window.pushButton.clicked.connect(self.toggle_recording)

        try:
            self.window.REC_path.setToolTip(
                "PC output directory for recording segments (for example: recordings/run01)"
            )
        except Exception:
            pass

        # Independent Control recording controls (no DMA restart).
        self.control_record_proc = None
        self.control_record_stopping = False
        self.control_record_stop_at = None
        self.control_record_events = queue.Queue()
        self.control_record_connected = False
        self.control_record_stop_confirmed = False
        self.control_record_widgets = [
            getattr(self.window, "REC_" + name) for name, _ in CONTROL_RECORD_CHANNELS
        ]
        self.window.Control_REC.setCheckable(False)
        self.window.Control_REC.setText("Control REC Start")
        self.window.Control_REC.clicked.connect(self.toggle_control_recording)
        self.window.Control_REC_avg.setCurrentIndex(0)
        self.window.Control_REC_avg.setToolTip("PS-only Control recording block average; 1 saves every input frame")
        self.window.Control_REC_path.setToolTip("PC output directory for Control recording")

        # ---------------------------------------------------------------------
        # Persistent stream
        # ---------------------------------------------------------------------

        self.stream = SSHControlStream()
        self._monitor_generation = 0
        self._monitor_state = "CONNECTING"
        self.stream.start()

        self.last_gui_update = time.perf_counter()

        self.timer = QTimer(self.window)
        self.timer.timeout.connect(self.update_gui)
        self.timer.start(GUI_UPDATE_MS)

        self.board_rec = {'adc':{'state':'UNKNOWN'},'control':{'state':'UNKNOWN'}}
        self.resume_paths = ResumePathStore()
        self.status_labels = {}; self.resume_buttons = {}
        toolbar = QToolBar('Recording status', self.window)
        toolbar.setMovable(False)
        self.window.addToolBar(toolbar)
        self.monitor_label = QLabel("Monitor: CONNECTING")
        toolbar.addWidget(self.monitor_label)
        toolbar.addSeparator()
        for stream in ('adc','control'):
            label=QLabel(stream.upper()+': UNKNOWN'); toolbar.addWidget(label); self.status_labels[stream]=label
            resume=QPushButton('Resume'); toolbar.addWidget(resume); self.resume_buttons[stream]=resume
            resume.clicked.connect(lambda checked=False,st=stream:self.resume_recording(st))
            check=QPushButton('Check Status'); toolbar.addWidget(check)
            check.clicked.connect(lambda checked=False,st=stream:self.refresh_board_recording(st))
            toolbar.addSeparator()
        # Preserve central widget geometry when adding the toolbar.
        self.window.resize(self.window.width(), self.window.height()+toolbar.sizeHint().height())
        self._render_board_recording('adc'); self._render_board_recording('control')
        QTimer.singleShot(0, self.initial_recording_status)
        self.window.destroyed.connect(self.shutdown)

    # -------------------------------------------------------------------------
    # Configuration
    # -------------------------------------------------------------------------

    def _update_pid_button_text(self):
        if self.window.PIDON.isChecked():
            self.window.PIDON.setText("PID Enabled")
        else:
            self.window.PIDON.setText("PID Disabled")

    def _update_ao_monitor(self, ao_index):
        # Select the correct DAC width for the selected monitored output.
        code_max = FIXED_AO20_MAX if ao_index >= len(AO_BASE) else FIXED_AO_MAX
        self.window.PIDoutdis.setRange(0, code_max)
        self.window.PIDoutdis.setFormat("%p%")
        self.window.PIDoutdis.setEnabled(True)
        self.window.PIDoutdis.setToolTip(
            f"AO{ao_index} {'20-bit' if ao_index >= len(AO_BASE) else '16-bit'} "
            "code from the 56-byte control DMA"
        )

    def collect_apply_writes(self):
        # ComboBox order has been deliberately made equal to FPGA encoding.
        avg_shift = self.window.comboBox.currentIndex()

        cordic_index = self.window.Cordicsel.currentIndex()
        i_ch = self.window.Ichansel.currentIndex()
        q_ch = self.window.Qchansel.currentIndex()

        pid_input_sel = self.window.PIDinsel.currentIndex()
        pid_enable = 1 if self.window.PIDON.isChecked() else 0

        # PID0 phase setpoint: UI radians -> signed32 BAM.
        setpoint_reg = rad_to_bam32(self.window.Setpoint.value())

        kp_reg = q16_16(self.window.PIDKp.value())
        ki_reg = q16_16(self.window.PIDKi.value())
        kd_reg = q16_16(self.window.PIDKd.value())

        # Existing Out_min/Out_max spin boxes now define the selected AO's
        # physical full-scale range. AO manual and AO center/offset are entered
        # directly in that physical unit.
        ao_phys_min = float(self.window.PIDoutmin.value())
        ao_phys_max = float(self.window.PIDoutmax.value())
        if not ao_phys_max > ao_phys_min:
            raise ValueError("Set AO physical min/max first (max must be > min)")

        ao_index = self.window.AOsel.currentIndex()
        ao_source = self.window.AO_source.currentIndex()
        ao_base = AO_REG_BASES[ao_index]
        is_ao20 = ao_index >= len(AO_BASE)
        code_max = FIXED_AO20_MAX if is_ao20 else FIXED_AO_MAX
        pid_gain = AO20_GAIN_PID if is_ao20 else AO_GAIN_PID

        ao_manual_phys = float(self.window.AOmanual.value())
        ao_center_phys = float(self.window.AOoffset.value())

        ao_manual = ao_abs_to_cts(ao_manual_phys, ao_phys_min, ao_phys_max, code_max)
        ao_center = ao_abs_to_cts(ao_center_phys, ao_phys_min, ao_phys_max, code_max)

        # PID0 internal limits follow the selected AO scaling, as before.
        pid_min = pid_limit_from_ao_code(0, ao_center, pid_gain)
        pid_max = pid_limit_from_ao_code(code_max, ao_center, pid_gain)

        if ao_source == 0:  # Manual: absolute physical value -> DAC code
            ao_gain_reg = AO_GAIN_MANUAL
            ao_offset_reg = 0
        else:               # PID: zero PID output -> requested physical center
            ao_gain_reg = pid_gain
            ao_offset_reg = ao_center

        x_reg, y_reg = CORDIC_REGS[cordic_index]

        ai_vref = self.ai_vref_widget.value() if self.ai_vref_widget is not None else 4.0
        ai_offset_writes = [
            (addr, ai_offset_volts_to_reg(w.value(), ai_vref))
            for addr, w in zip(REG_AI_OFFSETS, self.ai_offset_widgets)
        ]

        writes = [
            (REG_AVG_SHIFT, avg_shift),
            *ai_offset_writes,

            (x_reg, i_ch),
            (y_reg, q_ch),

            (PID_INPUT_SEL, pid_input_sel),
            (PID_SETPOINT, setpoint_reg),
            (PID_KP, kp_reg),
            (PID_KI, ki_reg),
            (PID_KD, kd_reg),
            (PID_OUT_MIN, u32(pid_min)),
            (PID_OUT_MAX, u32(pid_max)),
            (PID_CTRL, pid_enable),

            (ao_base + AO_SOURCE, ao_source),
            (ao_base + AO_MANUAL, ao_manual),
            (ao_base + AO_GAIN, ao_gain_reg),
            (ao_base + AO_OFFSET, ao_offset_reg),
            (ao_base + AO_MIN, FIXED_AO_MIN),
            (ao_base + AO_MAX, code_max),

            # Commit all shadow registers at once.
            (REG_APPLY, 1),
        ]

        return writes

    def _recording_in_progress(self):
        return (self.record_transition or self.record_proc is not None or
                self.control_record_proc is not None or any(x["state"] in ("LIVE","SPILL","UNKNOWN") for x in getattr(self,"board_rec",{}).values()))

    def _refresh_settings_buttons(self):
        enabled = not self.command_busy and not self._recording_in_progress()
        self.window.apply.setEnabled(enabled)
        self.window.PIDreset.setEnabled(enabled)

    def _capture_apply(self, writes):
        vref = float(self.ai_vref_widget.value()) if self.ai_vref_widget is not None else 4.0
        ai = dict(ai_vref_v=vref,
                  ai_offset_v=[float(w.value()) for w in self.ai_offset_widgets],
                  ai_offset_counts=[signed32(dict(writes)[a]) for a in REG_AI_OFFSETS])
        ao = dict(channel=self.window.AOsel.currentIndex(),
                  physical_min_v=float(self.window.PIDoutmin.value()),
                  physical_max_v=float(self.window.PIDoutmax.value()),
                  manual_requested_v=float(self.window.AOmanual.value()),
                  center_requested_v=float(self.window.AOoffset.value()))
        return ai, ao

    def _save_recording_settings(self, out_dir, stream, **recording):
        # Use a unique sidecar in the selected directory; do not change receiver paths.
        # The file describes the GUI start request, not a hardware sample timestamp.
        stamp = datetime.now(timezone.utc)
        token = stamp.strftime('%Y%m%dT%H%M%S_%fZ') + '_' + uuid.uuid4().hex[:8]
        path = os.path.join(out_dir, f'{stream.lower()}_settings_{token}.json')
        r = self.applied_registers
        def read(addr, signed=False):
            v = r.get(addr)
            return signed32(v) if signed and v is not None else v
        avg = read(REG_AVG_SHIFT)
        pid = dict(enable=read(PID_CTRL), input_sel=read(PID_INPUT_SEL),
                   setpoint_bam32=read(PID_SETPOINT, True),
                   kp_q16_16=read(PID_KP, True), ki_q16_16=read(PID_KI, True),
                   kd_q16_16=read(PID_KD, True), out_min=read(PID_OUT_MIN, True),
                   out_max=read(PID_OUT_MAX, True))
        for name in ('kp', 'ki', 'kd'):
            val = pid[name + '_q16_16']
            pid[name] = None if val is None else val / 65536.0
        pid['setpoint_rad'] = (None if pid['setpoint_bam32'] is None else
                               pid['setpoint_bam32'] * float(BAM_TO_RAD))
        cordic = {str(i): dict(i_channel=read(x), q_channel=read(y))
                  for i, (x, y) in CORDIC_REGS.items()}
        ao = {}
        for i, base in enumerate(AO_REG_BASES):
            ao[str(i)] = dict(source=read(base + AO_SOURCE), manual_code=read(base + AO_MANUAL),
                              gain_raw=read(base + AO_GAIN, True), offset_code=read(base + AO_OFFSET, True),
                              min_code=read(base + AO_MIN), max_code=read(base + AO_MAX),
                              physical_settings=copy.deepcopy(self.applied_ao.get(i)))
        data = dict(schema_version=1, kind='recording_start_settings', stream=stream,
                    recording_token=token, captured_at_utc=stamp.isoformat(),
                    board_host=SSH_HOST, last_apply_utc=self.last_apply_utc,
                    settings_status=('unknown_after_failed_write' if self.settings_uncertain else
                                     'last_successful_gui_apply' if self.last_apply_utc else 'no_gui_apply'),
                    hardware_readback_verified=False,
                    settings_scope='GUI-issued settings only; external writes and board resets not tracked',
                    ai_vref_v=None, ai_offset_v=None, ai_offset_counts=None,
                    display_ai_vref_v=(float(self.ai_vref_widget.value()) if self.ai_vref_widget is not None else 4.0),
                    main_avg=None if avg is None else 1 << avg,
                    pid0=pid, cordic=cordic, ao=ao,
                    register_values_u32={f'0x{a:08X}': v for a,v in sorted(r.items())},
                    adc_offset_corrected=False, control_avg_offset_corrected=True,
                    recording=recording)
        if self.applied_ai is not None:
            data.update(copy.deepcopy(self.applied_ai))
        with open(path, 'x', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        print(f'{stream} REC settings: {path}', flush=True)
        return path

    def _run_command_async(self, writes, success_message, apply_snapshot=None):
        """
        Run slow SSH/devmem work outside the Qt GUI thread.
        Results are returned through a thread-safe queue and consumed by update_gui().
        """
        if self.command_busy or self._recording_in_progress():
            self.window.statusbar.showMessage("Settings locked during recording or command", 3000)
            return

        self.command_busy = True
        self.window.apply.setEnabled(False)
        self.window.PIDreset.setEnabled(False)
        self.window.statusbar.showMessage("Sending command...")

        def worker():
            try:
                ssh_write_registers(writes)
                self.command_results.put((True, success_message, writes, apply_snapshot))
            except Exception as e:
                self.command_results.put((False, str(e), writes, apply_snapshot))

        threading.Thread(target=worker, daemon=True).start()

    def _check_command_results(self):
        try:
            ok, message, writes, apply_snapshot = self.command_results.get_nowait()
        except queue.Empty:
            return

        self.command_busy = False
        self._refresh_settings_buttons()

        if ok:
            if apply_snapshot is not None:
                ai, ao = apply_snapshot
                self.applied_registers.update({a: u32(v) for a,v in writes if a != REG_APPLY})
                self.applied_ai = ai
                self.applied_ao[ao['channel']] = ao
                self.last_apply_utc = datetime.now(timezone.utc).isoformat()
                self.settings_uncertain = False
            else:
                # PID reset may alter enable independently; do not assume the old setting.
                self.applied_registers.pop(PID_CTRL, None)
            self.window.statusbar.showMessage(message, 3000)
        else:
            # SSH may fail after partial writes; invalidate all cached settings.
            self.applied_registers.clear()
            self.applied_ai = None
            self.applied_ao.clear()
            self.last_apply_utc = None
            self.settings_uncertain = True
            self.window.statusbar.showMessage(f"Command failed: {message}", 8000)

    def apply_settings(self):
        try:
            writes = self.collect_apply_writes()
            ao_mode = (
                "Manual pass-through"
                if self.window.AO_source.currentIndex() == 0
                else "PID scaled"
            )
            self._run_command_async(writes, f"Apply complete ({ao_mode})", self._capture_apply(writes))
        except Exception as e:
            self.window.statusbar.showMessage(f"Apply setup failed: {e}", 8000)

    def reset_pid(self):
        """
        PID reset is a separate toggle command and does not need APPLY.
        Preserve the current enable bit while asserting bit1.
        """
        enable = 1 if self.window.PIDON.isChecked() else 0
        value = enable | 0x2
        self._run_command_async(
            [(PID_CTRL, value)],
            "PID0 reset command sent"
        )

    # -------------------------------------------------------------------------
    # Raw DMA recording
    # -------------------------------------------------------------------------

    def _selected_rec_avg(self):
        """Parse the leading integer from items such as '1024 avg'."""
        text = self.window.REC_avg.currentText().strip()
        token = text.split()[0]
        value = int(token)
        if value < 1:
            raise ValueError("REC_avg must be >= 1")
        return value

    def _record_output_dir(self):
        path = self.window.REC_path.toPlainText().strip()
        if not path:
            path = "recordings"
        return os.path.abspath(os.path.expanduser(path))

    def _set_record_button(self, text, enabled=True):
        self.window.pushButton.setText(text)
        self.window.pushButton.setEnabled(enabled)

    def _board_command(self, stream, op='T'):
        result=subprocess.run(['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=4',SSH_HOST,
                               f'python3 /root/recording_status.py {stream} {op}'],
                              capture_output=True,text=True,timeout=8)
        if result.returncode: raise RuntimeError(result.stderr.strip() or 'Status unavailable')
        return json.loads(result.stdout)

    def initial_recording_status(self):
        for st in ('adc','control'): self.refresh_board_recording(st)

    def _local_recording(self, stream):
        p=self.record_proc if stream=='adc' else self.control_record_proc
        return p is not None and p.poll() is None

    def _busy_recording(self, stream):
        return self.record_transition if stream=='adc' else self.control_record_stopping

    def _render_board_recording(self, stream):
        state=self.board_rec[stream]['state']
        sess=self.board_rec[stream].get('session',{})
        local=self._local_recording(stream); busy=self._busy_recording(stream)
        self.status_labels[stream].setText(f'{stream.upper()}: {state}'+(f' #{sess.get("session_id")}' if state in ('LIVE','SPILL') and sess.get('session_id') else ''))
        self.status_labels[stream].setToolTip(json.dumps(self.board_rec[stream],indent=2))
        self.resume_buttons[stream].setEnabled(state=='SPILL' and not busy and not local)
        button=self.window.pushButton if stream=='adc' else self.window.Control_REC
        if not busy:
            prefix='REC' if stream=='adc' else 'Control REC'
            button.setText(prefix+(' Stop' if local or state in ('LIVE','SPILL') else ' Start'))
            button.setEnabled(local or state in ('IDLE','LIVE','SPILL','FAILED'))
            if stream=='adc':
                self.window.REC_avg.setEnabled(state=='IDLE' and not local)
                self.window.REC_path.setEnabled(state in ('IDLE','SPILL') and not local)
            else:
                self._control_record_inputs_enabled(state in ('IDLE','FAILED') and not local)
                self.window.Control_REC_path.setEnabled(state in ('IDLE','SPILL','FAILED') and not local)

        path_widget = self._record_path_widget(stream)
        if state in ("LIVE", "SPILL") and not busy:
            restored = self.resume_paths.resolve(stream, sess)
            if restored is not None:
                if not local:
                    path_widget.setPlainText(str(restored))
                    path_widget.setEnabled(False)
                path_widget.setToolTip("Original folder matched to this recording session")
            elif not local:
                path_widget.setToolTip("Original folder not found; Resume will ask you to select it")
        elif state in ("IDLE", "FAILED"):
            path_widget.setToolTip("PC output directory for new recording")

    def _record_path_widget(self, stream):
        return self.window.REC_path if stream == "adc" else self.window.Control_REC_path

    def _resume_output_dir(self, stream, session):
        restored = self.resume_paths.resolve(stream, session)
        widget = self._record_path_widget(stream)
        if restored is not None:
            widget.setPlainText(str(restored))
            return str(restored)

        # Older recordings (before path metadata existed) and moved folders.
        # Never silently resume into the UI's default output path.
        typed = widget.toPlainText().strip()
        if typed and self.resume_paths.matches(stream, typed, session):
            directory = Path(typed).expanduser().resolve()
        else:
            initial = Path(typed).expanduser() if typed else Path.home()
            if not initial.is_dir():
                initial = Path.home()
            selected = QFileDialog.getExistingDirectory(
                self.window, f"Select original {stream.upper()} recording folder",
                str(initial))
            if not selected:
                return None
            directory = Path(selected).resolve()
            if not self.resume_paths.matches(stream, directory, session):
                result = QMessageBox.question(
                    self.window, "Confirm resume folder",
                    f"No matching session metadata was found in:\n{directory}\n\n"
                    f"Resume session {session['session_id']} into this folder anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No)
                if result != QMessageBox.StandardButton.Yes:
                    return None

        # Either matching sidecars or an explicit operator choice.
        self.resume_paths.remember(stream, directory, session)
        widget.setPlainText(str(directory))
        return str(directory)

    def refresh_board_recording(self, stream):
        try: self.board_rec[stream]=self._board_command(stream)
        except Exception as exc:
            self.board_rec[stream]={'state':'UNKNOWN','error':str(exc)}
            self.window.statusbar.showMessage(f'{stream}: {exc}',8000)
        self._render_board_recording(stream)
        self._refresh_settings_buttons()
        return self.board_rec[stream]

    def _stop_board_only(self, stream):
        if QMessageBox.question(self.window,'Stop recording',f'Stop existing {stream.upper()} session on board?') != QMessageBox.StandardButton.Yes:return
        try:self._board_command(stream,'Q')
        except Exception as exc:self.window.statusbar.showMessage(f'Stop not confirmed: {exc}',8000)
        self.refresh_board_recording(stream)

    def resume_recording(self, stream):
        if self._busy_recording(stream) or self._local_recording(stream):return
        status=self.refresh_board_recording(stream)
        if status['state']!='SPILL':return
        session=status['session']
        if self.command_busy:return
        directory = self._resume_output_dir(stream, session)
        if directory is None:
            return
        if stream=='adc':self.start_recording(session)
        else:self.start_control_recording(session)

    def toggle_recording(self):
        if self.record_transition:return
        status=self.refresh_board_recording('adc')
        if self._local_recording('adc'):self.stop_recording()
        elif status['state'] in ('LIVE','SPILL'):self._stop_board_only('adc')
        elif status['state']=='IDLE':self.start_recording()

    def start_recording(self, resume=None):
        if self.command_busy:
            self.window.statusbar.showMessage("Wait for Apply/Reset to finish before REC", 3000)
            return
        try:
            rec_avg = resume["rec_avg"] if resume else self._selected_rec_avg()
            out_dir = self._record_output_dir()
        except Exception as e:
            self.window.statusbar.showMessage(f"REC setup failed: {e}", 8000)
            return

        here = os.path.dirname(os.path.abspath(__file__))
        receiver = os.path.join(here, "ad7768_receiver_v14.py")
        if not os.path.isfile(receiver):
            self.window.statusbar.showMessage(
                f"REC start failed: missing {receiver}", 8000
            )
            return

        try:
            os.makedirs(out_dir, exist_ok=True)
            if not resume:
                self._save_recording_settings(out_dir, 'ADC', rec_avg=rec_avg)
                self.resume_paths.remember('adc', out_dir)
        except Exception as e:
            self.window.statusbar.showMessage(f"REC settings save failed: {e}", 8000)
            return

        self.record_transition = True
        self._refresh_settings_buttons()
        self._set_record_button("REC Starting...", False)
        self.window.REC_avg.setEnabled(False)
        self.window.REC_path.setEnabled(False)
        self.window.statusbar.showMessage(
            f"Starting recorder (REC_avg={rec_avg})..."
        )

        def worker():
            try:
                # Recording is deliberately independent of the control stream.
                # Recreate the board recorder for every requested REC_avg.
                #
                # IMPORTANT: reproduce the already-verified manual sequence.
                # Do not keep the SSH session that launches recordd alive while
                # waiting for the Unix socket; launch and readiness checking are
                # separate SSH calls.
                ssh_base = [
                    "ssh", "-T",
                    "-o", "BatchMode=yes",
                    "-o", "ConnectTimeout=5",
                    SSH_HOST,
                ]

                state=self._board_command('adc')
                if resume:
                    if state['state']!='SPILL' or any(state['session'][k]!=resume[k] for k in ('run_id','session_id','rec_avg')):
                        raise RuntimeError('ADC resume state changed')
                else:
                    if state['state']!='IDLE':raise RuntimeError('ADC recording already active; use Resume or Stop')
                    # 1) Stop only the previous recorder daemon, then remove its old socket.
                    stop_remote = (
                        f"pid=$(pgrep -f '^/root/ad7768_recordd_v(6|7|8|9)( |$)' | head -n 1); "
                        f"if [ -n \"$pid\" ]; then kill \"$pid\" 2>/dev/null || true; fi; "
                        f"sleep 0.3; rm -f /run/ad7768_stream.sock"
                    )
                    result = subprocess.run(
                        ssh_base + [stop_remote],
                        check=False,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    if result.returncode != 0:
                        detail = (result.stderr or result.stdout or "").strip()
                        raise RuntimeError(
                            f"board recorder cleanup failed (ssh rc={result.returncode})"
                            + (f": {detail[-240:]}" if detail else "")
                        )

                    # 2) Start recordd exactly like the successful manual board test:
                    #    nohup /root/ad7768_recordd_v9 ... >log 2>&1 &
                    start_remote = (
                        f"nohup {REMOTE_RECORD_DAEMON} "
                        f"-a {rec_avg} --ring-frames {RECORD_RING_FRAMES} "
                        f"--spill-dir {RECORD_SPILL_DIR} "
                        f"> /root/ad7768_recordd.log 2>&1 < /dev/null &"
                    )
                    result = subprocess.run(
                        ssh_base + [start_remote],
                        check=False,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    if result.returncode != 0:
                        detail = (result.stderr or result.stdout or "").strip()
                        raise RuntimeError(
                            f"board recorder launch failed (ssh rc={result.returncode})"
                            + (f": {detail[-240:]}" if detail else "")
                        )

                    # 3) Check readiness from fresh SSH calls.  This does not keep the
                    #    launch SSH session open and therefore mirrors the manual setup.
                    ready = False
                    last_detail = ""
                    for _ in range(30):
                        check = subprocess.run(
                            ssh_base + [
                                "test -e /run/ad7768_stream.sock && "
                                "pgrep -f '^/root/ad7768_recordd_v9( |$)' >/dev/null"
                            ],
                            check=False,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                        )
                        if check.returncode == 0:
                            ready = True
                            break
                        last_detail = (check.stderr or check.stdout or "").strip()
                        time.sleep(0.1)

                    if not ready:
                        log_result = subprocess.run(
                            ssh_base + ["tail -n 20 /root/ad7768_recordd.log 2>/dev/null"],
                            check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                        )
                        detail = (log_result.stdout or log_result.stderr or last_detail or "").strip()
                        raise RuntimeError(
                            "board recorder did not stay ready"
                            + (f": {detail[-400:]}" if detail else "")
                        )

                proc = subprocess.Popen(
                    [
                        sys.executable,
                        receiver,
                        "--host", SSH_HOST,
                        "-a", str(rec_avg),
                        "--segment-seconds", str(RECORD_SEGMENT_SECONDS),
                        "-o", out_dir,
                    ] + (["--resume-run",resume["run_id"],"--resume-session",str(resume["session_id"])] if resume else []),
                    stdin=None,
                    stdout=None,
                    stderr=None,
                )

                # Catch immediate launch errors while keeping GUI non-blocking.
                time.sleep(0.4)
                if proc.poll() is not None:
                    raise RuntimeError(
                        f"PC receiver exited immediately (rc={proc.returncode})"
                    )

                self.record_results.put(("started", proc, rec_avg, out_dir))

            except Exception as e:
                self.record_results.put(("error", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def stop_recording(self):
        proc = self.record_proc
        if proc is None or proc.poll() is not None:
            self.record_proc = None
            self._set_record_button("REC Start", True)
            self.window.REC_avg.setEnabled(True)
            self.window.REC_path.setEnabled(True)
            return

        self.record_transition = True
        self._set_record_button("REC Stopping...", False)
        self.window.statusbar.showMessage("Stopping recording...")

        def worker():
            try:
                # receiver_v14 handles SIGINT as an intentional REC stop and sends
                # the board-side --stop command before it exits.
                proc.send_signal(signal.SIGINT)
                try:
                    rc = proc.wait(timeout=8.0)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        rc = proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        rc = proc.wait()
                self.record_results.put(("stopped", rc))
            except Exception as e:
                self.record_results.put(("error", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def _check_record_results(self):
        try:
            item = self.record_results.get_nowait()
        except queue.Empty:
            # Detect an unexpected receiver exit after a successful start.
            if (self.record_proc is not None and
                    self.record_proc.poll() is not None and
                    not self.record_transition):
                rc = self.record_proc.returncode
                self.record_proc = None
                self._set_record_button("REC Start", True)
                self.window.REC_avg.setEnabled(True)
                self.window.REC_path.setEnabled(True)
                self.window.statusbar.showMessage(
                    f"Recording stopped unexpectedly (rc={rc})", 8000
                )
                self.refresh_board_recording("adc")
            return

        kind = item[0]
        self.record_transition = False

        if kind == "started":
            _, proc, rec_avg, out_dir = item
            self.record_proc = proc
            self._set_record_button("REC Stop", True)
            self.window.statusbar.showMessage(
                f"Recording: REC_avg={rec_avg}, path={out_dir}", 5000
            )

        elif kind == "stopped":
            _, rc = item
            self.record_proc = None
            self._set_record_button("REC Start", True)
            self.window.REC_avg.setEnabled(True)
            self.window.REC_path.setEnabled(True)
            self.window.statusbar.showMessage(
                f"Recording stopped (rc={rc})", 5000
            )

        elif kind == "error":
            _, message = item
            self.record_proc = None
            self._set_record_button("REC Start", True)
            self.window.REC_avg.setEnabled(True)
            self.window.REC_path.setEnabled(True)
            self.window.statusbar.showMessage(f"REC failed: {message}", 8000)
        self.refresh_board_recording("adc")

    # -------------------------------------------------------------------------
    # Control DMA recording (independent of ADC recording and monitoring)
    # -------------------------------------------------------------------------

    def _selected_control_mask(self):
        mask = 0
        for widget, (_, bit) in zip(self.control_record_widgets, CONTROL_RECORD_CHANNELS):
            if widget.isChecked():
                mask |= 1 << bit
        if not mask:
            raise ValueError("Select at least one Control channel")
        return mask

    def _control_record_output_dir(self):
        path = self.window.Control_REC_path.toPlainText().strip() or "recordings/control"
        return os.path.abspath(os.path.expanduser(path))

    def _control_record_inputs_enabled(self, enabled):
        for widget in self.control_record_widgets:
            widget.setEnabled(enabled)
        self.window.Control_REC_path.setEnabled(enabled)
        self.window.Control_REC_avg.setEnabled(enabled)

    def _control_record_idle(self):
        self.control_record_proc = None
        self.control_record_stopping = False
        self.control_record_stop_at = None
        self.window.Control_REC.setEnabled(True)
        self.window.Control_REC.setText("Control REC Start")
        self._control_record_inputs_enabled(True)

    def toggle_control_recording(self):
        if self.control_record_stopping:return
        status=self.refresh_board_recording('control')
        if self._local_recording('control'):self.stop_control_recording()
        elif status['state'] in ('LIVE','SPILL'):self._stop_board_only('control')
        elif status['state'] in ('IDLE','FAILED'):self.start_control_recording()

    def start_control_recording(self, resume=None):
        if self.command_busy:
            self.window.statusbar.showMessage("Wait for Apply/Reset to finish before REC", 3000)
            return
        if self.control_record_proc is not None:
            return
        try:
            mask = resume["channel_mask"] if resume else self._selected_control_mask()
            rec_avg = resume["rec_avg"] if resume else int(self.window.Control_REC_avg.currentText().split()[0])
            if not 1 <= rec_avg <= 1024:
                raise ValueError("Control REC_avg must be 1..1024")
            out_dir = self._control_record_output_dir()
            receiver = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    CONTROL_RECORD_RECEIVER)
            if not os.path.isfile(receiver):
                raise FileNotFoundError(receiver)
            os.makedirs(out_dir, exist_ok=True)
            extra=[]
            if resume:
                extra=['--resume-run',resume['run_id'],'--resume-session',str(resume['session_id'])]
            else:
                shift=self.applied_registers.get(REG_AVG_SHIFT)
                rate=256000.0/(1<<shift)/rec_avg if shift is not None and not self.settings_uncertain else None
                if rate is not None:extra=['--sample-rate-hz',str(rate)]
                self._save_recording_settings(out_dir, 'Control', channel_mask=mask, rec_avg=rec_avg, sample_rate_hz=rate)
                self.resume_paths.remember('control', out_dir)
            proc = subprocess.Popen(
                [sys.executable, receiver, "--host", SSH_HOST,
                 "--mask", f"{mask:04x}", "--rec-avg", str(rec_avg),
                 "--segment-seconds", str(RECORD_SEGMENT_SECONDS), "-o", out_dir]+extra,
                stdin=subprocess.DEVNULL, stdout=None, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                start_new_session=True,
            )
        except Exception as exc:
            self.window.statusbar.showMessage(f"Control REC start failed: {exc}", 8000)
            return

        self.control_record_proc = proc
        self.control_record_connected = False
        self.control_record_stop_confirmed = False
        self._control_record_inputs_enabled(False)
        self.window.Control_REC.setText("Control REC Stop")
        self.resume_buttons["control"].setEnabled(False)
        self.window.statusbar.showMessage(f"Control receiver starting: mask={mask:04X}, REC_avg={rec_avg}", 5000)

        # Drain receiver logs off the Qt thread. Only status events enter the GUI.
        def read_logs():
            try:
                with proc.stderr:
                    for line in proc.stderr:
                        msg = line.strip()
                        print(line, end="", file=sys.stderr, flush=True)
                        if msg.startswith(("Connected:", "Disconnected:", "Board: OK stopped",
                                           "Recording error:", "Board stop not confirmed:",
                                           "Initial start not confirmed")):
                            self.control_record_events.put((proc, msg))
            finally:
                self.control_record_events.put((proc, None))

        self.control_record_log_thread = threading.Thread(target=read_logs, daemon=True)
        self.control_record_log_thread.start()

    def stop_control_recording(self):
        proc = self.control_record_proc
        if proc is None or self.control_record_stopping:
            return
        if proc.poll() is not None:
            self._check_control_record_results()
            return
        self.control_record_stopping = True
        self.control_record_stop_at = time.monotonic()
        self.window.Control_REC.setText("Control REC Stopping...")
        self.window.Control_REC.setEnabled(False)
        try:
            proc.send_signal(signal.SIGINT)
        except ProcessLookupError:
            pass
        except OSError as exc:
            self.control_record_stopping = False
            self.control_record_stop_at = None
            self.window.Control_REC.setEnabled(True)
            self.window.Control_REC.setText("Control REC Stop")
            self.window.statusbar.showMessage(f"Control REC stop failed: {exc}", 8000)

    def _check_control_record_results(self):
        proc = self.control_record_proc
        if proc is None:
            return
        while True:
            try:
                source, msg = self.control_record_events.get_nowait()
            except queue.Empty:
                break
            if source is not proc or msg is None:
                continue
            if msg.startswith("Connected:"):
                self.control_record_connected = True
                if not self.control_record_stopping:
                    self.window.statusbar.showMessage("Control recording connected", 5000)
                    self.refresh_board_recording("control")
            elif msg.startswith("Board: OK stopped"):
                self.control_record_stop_confirmed = True
            elif not self.control_record_stopping:
                self.window.statusbar.showMessage("Control REC: " + msg, 8000)

        rc = proc.poll()
        if rc is not None:
            # Wait for the log reader to drain the final board STOP acknowledgement.
            if self.control_record_log_thread.is_alive():
                return
            # Drain any events queued between the first drain and thread exit.
            while True:
                try:
                    source, msg = self.control_record_events.get_nowait()
                except queue.Empty:
                    break
                if source is proc and msg and msg.startswith("Board: OK stopped"):
                    self.control_record_stop_confirmed = True
            ok = rc == 0 and self.control_record_stop_confirmed
            self._control_record_idle()
            self.refresh_board_recording("control")
            if ok:
                self.window.statusbar.showMessage("Control recording stopped (board confirmed)", 5000)
            else:
                self.window.statusbar.showMessage(
                    f"Control receiver ended (rc={rc}); board stop not confirmed. Check terminal.", 12000)
                print("Control REC: board stop not confirmed. If this was your session, "
                      "check board before restarting; use control_receiver_v4.py --stop-only "
                      "when an intentional board stop is needed.", file=sys.stderr, flush=True)
        elif self.control_record_stopping and self.control_record_stop_at is not None:
            if time.monotonic() - self.control_record_stop_at > 20:
                self.control_record_stop_at = None
                self.window.statusbar.showMessage(
                    "Control REC still stopping; check terminal. Receiver not force-killed.", 12000)

    # -------------------------------------------------------------------------
    # Streaming / plots
    # -------------------------------------------------------------------------

    def selected_phase_from_frames(self, frames):
        cordic = self.window.Cordicsel.currentIndex()

        if cordic == 0:
            return frames["phase0"].astype(np.float64) * BAM_TO_RAD

        if cordic == 1:
            return frames["phase1"].astype(np.float64) * BAM_TO_RAD

        # phase2 is not included in the current 56-byte control DMA payload.
        return None

    def update_gui(self):
        # Finish any Apply/Reset operation without ever blocking Qt's event loop.
        self._check_command_results()
        self._check_record_results()
        self._check_control_record_results()
        self._refresh_settings_buttons()

        now = time.perf_counter()
        gui_dt_ms = (now - self.last_gui_update) * 1000.0
        self.last_gui_update = now
        self.window.Looptime.display(gui_dt_ms)

        frames, generation, monitor_state = self.stream.take_all()
        if monitor_state != self._monitor_state:
            self._monitor_state = monitor_state
            self.monitor_label.setText(f"Monitor: {monitor_state}")

        if generation != self._monitor_generation:
            # A live plot must not present pre-disconnect and post-reconnect
            # phase samples as one continuous local history.
            self._monitor_generation = generation
            self.phase_history.clear()
            self.phase_curve.setData([])
            self.load_rms()

        if len(frames) == 0:
            return

        cordic = self.window.Cordicsel.currentIndex()
        i_ch = self.window.Ichansel.currentIndex()
        q_ch = self.window.Qchansel.currentIndex()

        # CORDIC0/1 use averaged channels and those AVG values are present in
        # the current control DMA stream.
        if cordic in (0, 1):
            i_cts = frames[f"avg{i_ch}"].astype(np.float64)
            q_cts = frames[f"avg{q_ch}"].astype(np.float64)

            vref = self.ai_vref_widget.value() if self.ai_vref_widget is not None else 4.0
            i = adc_counts_to_physical(i_cts, vref)
            q = adc_counts_to_physical(q_cts, vref)

            # One GUI refresh = every sample that arrived since last refresh,
            # displayed in physical volts rather than ADC counts.
            self.iq_curve.setData(i, q)

            phase = self.selected_phase_from_frames(frames)

            if phase is not None and len(phase):
                self.phase_history.extend(phase.tolist())
                hist = np.asarray(self.phase_history, dtype=np.float64)
                self.phase_curve.setData(hist)

                current_phase = float(phase[-1])
                self.window.Cordicphase.display(current_phase)

                setpoint = float(self.window.Setpoint.value())
                error = float(wrapped_phase_error(setpoint, current_phase))
                self.window.PIDer.display(error)

        else:
            # CORDIC2 is raw. Current control DMA does not stream raw I/Q nor phase2.
            self.window.statusbar.showMessage(
                "CORDIC2 selected: raw I/Q and phase2 are not in the current control DMA."
            )

        # All six AO monitor channels are carried by the 56-byte stream.
        ao_index = self.window.AOsel.currentIndex()
        if 0 <= ao_index < len(AO_REG_BASES):
            ao_code = int(frames[f"ao{ao_index}"][-1])
            code_max = FIXED_AO20_MAX if ao_index >= len(AO_BASE) else FIXED_AO_MAX
            ao_phys = ao_cts_to_abs(
                ao_code,
                self.window.PIDoutmin.value(),
                self.window.PIDoutmax.value(),
                code_max,
            )
            if math.isfinite(ao_phys):
                self.window.PIDOdis.display(ao_phys)
            self.window.PIDoutdis.setValue(ao_code)

    def load_rms(self):
        """
        RMS-phase display uses standard deviation about the mean of the currently
        retained phase waveform, which is useful as a lock-noise indicator.
        """
        if not self.phase_history:
            self.window.Phaserms.display(0.0)
            return

        data = np.asarray(self.phase_history, dtype=np.float64)
        rms = float(np.std(data))
        self.window.Phaserms.display(rms)

    def shutdown(self):
        try:
            self.timer.stop()
        except Exception:
            pass

        # Stop Control independently, letting the receiver finalize and send Q.
        proc = getattr(self, "control_record_proc", None)
        if proc is not None:
            try:
                if proc.poll() is None:
                    if not self.control_record_stopping:
                        proc.send_signal(signal.SIGINT)
                    proc.wait(timeout=25.0)
                self.control_record_log_thread.join(timeout=2.0)
                confirmed = self.control_record_stop_confirmed
                while True:
                    try:
                        source, msg = self.control_record_events.get_nowait()
                    except queue.Empty:
                        break
                    if source is proc and msg and msg.startswith("Board: OK stopped"):
                        confirmed = True
                if proc.returncode != 0 or not confirmed:
                    print("Control REC shutdown: board stop not confirmed; check board.", file=sys.stderr)
            except (OSError, subprocess.TimeoutExpired) as exc:
                print(f"Control REC shutdown incomplete: {exc}; check board before restarting.",
                      file=sys.stderr)
            finally:
                self.control_record_proc = None

        # Stop an active recording intentionally so receiver_v14 can close the
        # current session instead of leaving the board in spill mode.
        try:
            if self.record_proc is not None and self.record_proc.poll() is None:
                self.record_proc.send_signal(signal.SIGINT)
                try:
                    self.record_proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    self.record_proc.terminate()
        except Exception:
            pass

        try:
            self.stream.stop()
        except Exception:
            pass


def main():
    app = QApplication(sys.argv)

    here = os.path.dirname(os.path.abspath(__file__))
    ui_path = os.path.join(here, "PIDctrl_ai_offset_rec_avg.ui")

    gui = PIDControllerGUI(ui_path)
    gui.window.show()

    exit_code = app.exec()
    gui.shutdown()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
