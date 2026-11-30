# Samwise Ground Station

An optimized, mission-ready LoRA communication system designed for coordinating with the Samwise Cubesat. Optimized for high-performance monitoring on Raspberry Pi or CircuitPython microcontrollers.

## 📁 System Architecture

The ground station is designed with a modular, object-oriented architecture to ensure reliable data capture even during high-throughput satellite passes.

```text
ground_station/              # Python package (imported as 'gs')
├── code.py                  # Main entry point (the firmware/script you run)
├── requirements.txt         # Python dependencies (Pydantic for RPi, optional on CircuitPython)
├── __init__.py              # Module initialization exposing main APIs
├── config.py                # Radio/protocol settings with flight software code pointers
├── radio_initialization.py  # Platform-agnostic hardware setup (Pi/Pico/Feather)
├── radio_commands.py        # OOP LoraRadio class with high-level mission commands
├── protocol.py              # Packet architecture: Base Packet class with inheritance
├── ui.py                    # Non-blocking Interactive UI and Debug Listen modes
├── state.py                 # Optimized persistent state manager (low file I/O)
├── models.py                # Data models: Packet, BeaconPacket, AdcsTelemetryPacket
│                            # (Pydantic on RPi, simple classes on CircuitPython)
├── logger.py                # Mission telemetry logger (CSV + structured console)
├── logs/                    # Persistent telemetry CSV archives (Auto-generated)
├── lib/                     # CircuitPython libraries (.mpy files)
│   ├── adafruit_rfm9x.mpy
│   ├── adafruit_hashlib/
│   └── circuitpython_hmac.mpy
└── tests/                   # Unit tests for protocol and decoding logic
```

### Key Architectural Improvements:

#### Object-Oriented Radio Interface
The **`LoraRadio`** class in `radio_commands.py` provides a clean OOP wrapper around the low-level RFM9x hardware, encapsulating both hardware access and high-level mission commands.

#### Packet Inheritance Hierarchy
The **`Packet`** base class in `models.py` handles radio-level protocol (authentication, parsing), while specialized classes like **`BeaconPacket`** and **`AdcsTelemetryPacket`** understand their specific data formats.

#### Optimized State Management
The **`StateManager`** in `state.py` minimizes file I/O for high-throughput scenarios (file transfer protocol requires tens of thousands of packets), using batched writes and atomic file operations.

#### Flight Software Integration
All configuration in **`config.py`** includes code pointers to corresponding flight software implementations, ensuring ground station and satellite stay synchronized.

### Why we split the software this way:
*   **Separation of Concerns**: Decouples radio hardware (`radio_initialization.py`) from orbital protocol (`protocol.py`) and operator interface (`ui.py`).
*   **Mission Reliability**: Heavy operations like telemetry logging and state persistence are optimized to prevent blocking the mission-critical radio polling loop.
*   **Type Safety**: Data models provide structured validation (Pydantic on RPi, simple classes on CircuitPython) to ensure malformed satellite data is caught and handled.
*   **Platform Compatibility**: Automatic detection and graceful degradation between CPython (RPi) and CircuitPython (Pico/Feather).
*   **Maintainability**: Code pointers to flight software ensure ground station configurations stay synchronized with satellite implementations.

---

## 🚀 Getting Started

### 1. Main Entrypoint
The **`code.py`** file is the system's entrypoint. It initializes the hardware, loads the latest mission state, and launches the operator menu.

### 2. Running on Raspberry Pi (Recommended)
Perfect for fixed ground stations.

**Installation:**
```bash
# Install in editable mode (recommended for development)
pip3 install -e .

# Or install normally
pip3 install .

# For development with testing tools
pip3 install -e .[dev]
```

**Run:**
```bash
python3 code.py
```

**Verify Blinka**: Ensure the Adafruit Blinka library is configured for your Pi's hardware pins.

### 3. Running on CircuitPython Microcontrollers (Pico 2 / Feather M4)
Perfect for portable/field ground stations.

#### Hardware Requirements
- **Pico 2** or **Feather M4 Express** board
- **RFM9x LoRA Radio Module** (433/868/915 MHz)
- **Proper antenna** tuned for your frequency (438.1 MHz for Samwise)
- **USB cable** for power and serial monitoring

#### Step-by-Step Deployment

**1. Install CircuitPython Firmware**
- **Pico 2**: Download from [circuitpython.org/board/raspberry_pi_pico2](https://circuitpython.org/board/raspberry_pi_pico2/)
- **Feather M4**: Download from [circuitpython.org/board/feather_m4_express](https://circuitpython.org/board/feather_m4_express/)
- Hold BOOTSEL button while plugging in USB
- Drag the `.uf2` file to the `RPI-RP2` drive
- Board will reboot and appear as `CIRCUITPY`

**2. Install Required Libraries**
The ground station needs these CircuitPython libraries (already included in `lib/`):
```bash
# Copy the entire lib/ folder to your device
cp -r lib/ /Volumes/CIRCUITPY/
```

Libraries included:
- `adafruit_rfm9x.mpy` - LoRA radio driver
- `adafruit_hashlib/` - SHA256 for HMAC authentication
- `circuitpython_hmac.mpy` - HMAC for packet authentication

**3. Deploy Ground Station Code**
Copy all Python files to the root of the `CIRCUITPY` drive:
```bash
# From the ground_station/ directory:
cd /path/to/samwise-flight-software/ground_station

# Copy all Python modules
cp *.py /Volumes/CIRCUITPY/

# The device should now have:
# /CIRCUITPY/code.py
# /CIRCUITPY/__init__.py
# /CIRCUITPY/config.py
# /CIRCUITPY/models.py
# /CIRCUITPY/protocol.py
# /CIRCUITPY/radio_initialization.py
# /CIRCUITPY/radio_commands.py
# /CIRCUITPY/state.py
# /CIRCUITPY/ui.py
# /CIRCUITPY/logger.py
# /CIRCUITPY/lib/ (with all .mpy files)
```

**4. Connect and Monitor**

Using **tio** (recommended):
```bash
# macOS/Linux
brew install tio  # or apt install tio

# Find your device (usually /dev/tty.usbmodem* on Mac)
ls /dev/tty.*

# Connect
tio /dev/tty.usbmodem1101

# Press Ctrl+C to interrupt, Ctrl+D to reload
```

Using **VSCode Serial Monitor**:
1. Install "Serial Monitor" extension
2. Press `Ctrl+Shift+P` → "Serial Monitor: Start Monitoring"
3. Select port (e.g., `/dev/tty.usbmodem*` or `COM3`)
4. Set baud rate: `115200`

**5. Verify Operation**
You should see:
```
=== Samwise Ground Station ===
Interactive LoRA Communication System (Refactored)

Select mode:
1. Debug Listen Mode (watch for any packets)
2. Interactive Command Mode

Enter choice (1 or 2):
```

#### CircuitPython Limitations
⚠️ **Known Differences from Raspberry Pi:**
- **No Pydantic**: Models use simple Python classes instead (automatic fallback)
- **Limited CSV logging**: Works but may be slower for high-throughput scenarios
- **Degraded interactive mode**: Input checking uses polling instead of `select()`
- **Memory constraints**: Less RAM available than RPi (2MB on Pico vs 1GB+ on RPi)

✅ **What Works on CircuitPython:**
- Radio communication (RX/TX)
- Beacon decoding
- Debug Listen Mode
- HMAC authentication
- State persistence
- Telemetry logging

#### Troubleshooting CircuitPython

**Issue: Code not running**
- Press `Ctrl+C` then `Ctrl+D` in serial terminal to soft reset
- Check for syntax errors in serial output
- Verify all files copied correctly

**Issue: Import errors**
```python
ImportError: no module named 'adafruit_rfm9x'
```
- Ensure `lib/` folder is copied to device root
- Check that `.mpy` files match your CircuitPython version

**Issue: Radio not initializing**
```
OSError: [Errno 19] No such device
```
- Verify SPI wiring (check `radio_initialization.py` for pin mappings)
- Ensure RFM9x module is properly connected
- Try different CS/RESET pins if needed

**Issue: Out of memory**
```
MemoryError: memory allocation failed
```
- CircuitPython has limited RAM (~2MB)
- Reduce logging verbosity in `logger.py`
- Consider using RPi for high-throughput operations

---

## 🛠️ Operations & Modes

### 📡 Debug Listen Mode
A "read-only" high-speed monitoring mode.
*   **Continuous radio polling**: Optimized for 10ms latency.
*   **Automated Beacon Decoding**: Instantly parses incoming beacons into human-readable telemetry.
*   **UTC Centric**: All timestamps follow ISO-8601 UTC for coordination with mission TLEs.

### 🎮 Interactive Command Mode
The primary mode for satellite control.
*   **Non-Blocking Logic**: The radio continues to monitor for satellite packets *even while you are typing commands*. You will never miss data while interacting with the menu.
*   **HMAC Authentication**: Every outgoing command is cryptographically signed and sequence-checked to prevent replays.
*   **Lazy Saving**: State is cached in RAM and committed to the SD card periodically to protect your hardware during high-speed burst operations.

---

## 📊 Mission Telemetry

The local radio archives accepted beacons in **`logs/telemetry_log.csv`**.
*   **Raw Traceability**: The logs include the raw hex payload for forensic recovery.
*   **Link Quality**: RSSI and SNR (Signal-to-Noise Ratio) are tracked for every packet to analyze antenna performance during a pass.

### Packet collector and dashboard

For implementation status and live acceptance checks, see the [packet ingestion handoff](../docs/ground-station-packet-ingestion.md).

From the repository's `ground_station/` directory, replay a beacon into a local
SQLite database and then start the receive-only collector. This workflow runs on
CPython without radio hardware. The collector serves the dashboard and telemetry
at `http://127.0.0.1:8000`. `SAMWISE_RECEPTION_DB` defaults to
`logs/receptions.sqlite3` and can point to another writable path.

```bash
.venv/bin/python -m ground_station replay tests/test_data/beacon_packet.hex
.venv/bin/python -m ground_station collector
```

The dashboard shows the latest packets and can page through older receptions.
`GET /telemetry?limit=20&before=<receipt_id>` returns up to 20 records older than
the cursor in chronological order. Use the first result's receipt ID as the
next cursor. Omit `before` to start at the latest page. `/ws` replays recent
history before streaming new commits. A direct `replay` writes the database and
is visible after a dashboard reload. Use `send-capture` to see a live update.
The dashboard can also read stored history over HTTP if its WebSocket is
unavailable. The log retains the original bytes of unknown and invalid frames.

External beacon decoding accepts the fixture-backed callsigns `KC3WNY` and
`TEMPCS` by default. Set `SAMWISE_BEACON_CALLSIGNS` to a comma-separated list
of verified six-character callsigns to override them. Changes to decoder
settings apply to newly stored receptions.

#### Merry and Pippin

Configure `SAMWISE_MERRY_TOKEN` or `SAMWISE_PIPPIN_TOKEN` on the collector with a
different secret for each station. Set `SAMWISE_PI_TOKEN` on the sending Pi to its
matching secret. For a hex capture with the RadioHead header already removed,
send it with the `length-prefixed` format if the first byte is the payload length.

```bash
.venv/bin/python -m ground_station send-capture capture.hex \
  --station merry --url http://127.0.0.1:8000 --framing length-prefixed
```

Use the loopback URL for testing on the collector host. On a separate Pi, use its
privately reachable HTTPS URL. For repeats of the same delivery, pass the same
stable `--event-id` and capture `--received-at` (UTC epoch seconds). Without an
explicit ID, the command hashes the capture contents, framing and receive time.
When a receive time is omitted, it uses the file's modification time.
Capture input can contain up to 16 KiB of hexadecimal text and one frame of up
to 4,096 decoded bytes.

The SSI-owned HTTP contract is `POST /ingest/pi/merry` or
`POST /ingest/pi/pippin` with `Authorization: Bearer <station-token>` and a JSON
body containing `id`, `received_at` (UTC epoch seconds), and `raw` (base64).
Optional fields are `rssi`, `snr`, `crc_ok`, and `framing`. Use `radiohead` for a
full frame, `length-prefixed` after removing the four-byte RadioHead header, or
`beacon-content` for the beacon bytes alone. Omit `framing` if it is unknown.

#### TinyGS

Set `SAMWISE_TINYGS_TOKEN` and `SAMWISE_TINYGS_MISSION` to enable
`POST /ingest/tinygs`. The provisional development contract uses bearer
authentication and JSON with `id`, `satellite`, `serverTime` (UTC epoch
milliseconds), and `raw` (base64). Optional fields are `station`, `rssi`, `snr`,
and `crc_error`. `satellite` must match the configured mission.
`SAMWISE_TINYGS_FRAMING` uses the same three frame formats as Pi intake. Leave
it unset to preserve unknown frames until the provider format is verified.
An identical TinyGS delivery still returns its original receipt after a collector
framing change.

Both intakes accept up to 16 KiB of JSON and 4,096 decoded packet bytes.
Intake and capture replay allow historical receive times and reject timestamps
more than five minutes ahead of the collector clock. A successful response
gives a `receipt_id`. A new reception returns `201`, an identical retry `200`,
and a conflicting reuse of an ID `409`. On transient
storage failure, retry the same delivery and ID after a `503`.

Before enabling live delivery, confirm the TinyGS mission identifier and obtain
an actual webhook sample. Verify the incoming authentication, frame encoding,
IDs, and timestamps against it. Validate the flight build's radio settings and
the checked-in [`samwise.ksy`](samwise.ksy) against a bench reception for
[TinyGS onboarding](https://tinygs.com/tutorials/how-to-add-new-satellite/).
Run one Uvicorn worker on loopback so live updates reach its connected
dashboards. Forward only the exact `POST /ingest/tinygs` route from the public
HTTPS proxy. Keep the dashboard, Pi routes, and radio command routes on the
internal network.

---

## ⚙️ Configuration

Mission-specific settings (Frequency: 438.1 MHz, HMAC Keys, etc.) should be adjusted in **`config.py`**.

**Note**: The ground station automatically synchronizes its `boot_count` whenever it hears a beacon, ensuring that your next command is always correctly authenticated without manual setup.

### 🛡️ Packet Filtering (Noise Rejection)

The ground station includes built-in filters to reject noisy packets not from the Samwise satellite:

#### **1. RSSI Threshold Filter**
Drops packets with signal strength below -120 dBm (very weak/noisy signals).

```python
# In config.py
RSSI_THRESHOLD = -120          # Minimum signal strength in dBm
ENABLE_RSSI_FILTER = True      # Enable/disable RSSI filtering
```

**When a packet is dropped:**
```
PACKET DROPPED | RSSI too low: -125 dBm < -120 dBm threshold
```

#### **2. Callsign Verification**
Verifies that beacons contain the expected amateur radio callsign suffix (**KC3WNY**) assigned to Samwise.

```python
# In config.py
EXPECTED_CALLSIGN = "KC3WNY"   # FCC-assigned callsign for Samwise
ENABLE_CALLSIGN_FILTER = True  # Enable/disable callsign verification
```

**When a packet is dropped:**
```
PACKET DROPPED | Callsign mismatch: 'AB1CDE' (expected 'KC3WNY')
```

**Use Cases:**
- **Dense RF environments**: Filter out packets from other LoRA devices
- **Satellite passes**: Reject ground reflections and multipath interference
- **Testing/debugging**: Disable filters to see all received packets

**To disable filtering** (e.g., for debugging):
```python
config = {
    # ... other settings ...
    'enable_rssi_filter': False,      # Accept all signal strengths
    'enable_callsign_filter': False,  # Accept all callsigns
}
```

---

## 🔧 Platform Comparison

| Feature | Raspberry Pi (CPython) | CircuitPython (Pico/Feather) |
|---------|------------------------|------------------------------|
| **Radio Communication** | ✅ Full support | ✅ Full support |
| **Debug Listen Mode** | ✅ Full support | ✅ Full support |
| **Interactive Command Mode** | ✅ Full support | ⚠️ Degraded (polling-based input) |
| **Beacon Decoding** | ✅ Pydantic validation | ✅ Simple classes |
| **HMAC Authentication** | ✅ Full support | ✅ Full support |
| **CSV Telemetry Logging** | ✅ High-throughput | ⚠️ Limited by RAM/storage |
| **State Persistence** | ✅ Atomic file ops | ⚠️ Basic file ops |
| **Memory Available** | 1GB+ | ~2MB |
| **Best Use Case** | **Permanent ground stations** | **Portable/field operations** |

**Recommendation**: Use **Raspberry Pi** for primary ground stations. Use **CircuitPython** devices for portable/backup stations.
