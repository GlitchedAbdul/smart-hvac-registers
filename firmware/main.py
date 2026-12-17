"""
HVAC Pico 2 Node - MicroPython Firmware
=========================================
Runs on each Raspberry Pi Pico 2 (RP2350). Reads temperature from a
DS18B20 (1-Wire), detects room occupancy via dual PIR sensors
(entry/exit counting), and controls an SG90 servo for the HVAC
register. Communicates with the Pi 4 over USB serial.

Flash this onto each Pico 2 as main.py. Before flashing, change NODE_ID
to a unique name for each room ("room1", "room2", "room3").

Wiring (Pico 2):
  ┌─────────────────────────────────────────────────────────────────┐
  │ DS18B20 Temperature Sensor (1-Wire)                             │
  │   VCC (red)    → 3V3     (pin 36)                               │
  │   DATA (yellow)→ GP22    (pin 29)  + 4.7kΩ pull-up to 3V3       │
  │   GND (black)  → GND     (pin 28)                               │
  │                                                                 │
  │ PIR Sensors (dual - entry/exit counting)                        │
  │   PIR 1 (outside) OUT → GP20 (pin 26)                           │
  │   PIR 2 (inside)  OUT → GP21 (pin 27)                           │
  │   Both: VCC → 5V rail, GND → GND (3.3V output)                  │
  │                                                                 │
  │ SG90 Servo                                                      │
  │   Signal (orange) → GP0  (pin 1)                                │
  │   VCC (red)       → 5V rail (not through the Pico)              │
  │   GND (brown)     → GND  (pin 3)                                │
  │                                                                 │
  │ USB: to Pi 4 via data-only adapter (Pico is powered by 5V rail) │
  └─────────────────────────────────────────────────────────────────┘

Dependencies:
  - MicroPython 1.22+ for RP2350 (Pico 2)
  - Built-in modules: onewire, ds18x20, machine, struct
"""

import sys
import json
import select
import time
from machine import Pin, PWM
import onewire
import ds18x20


# ── CONFIG (change per node) ─────────────────────────────────────────
NODE_ID = "room1"            # Change to "room2", "room3" for other nodes

# Pin assignments
DS18B20_PIN = 22             # 1-Wire data pin for DS18B20
PIR_OUTSIDE_PIN = 20         # PIR 1 — outside the doorway
PIR_INSIDE_PIN = 21          # PIR 2 — inside the doorway
SERVO_PIN = 0                # PWM pin for SG90 servo

# Servo pulse width range (microseconds) — SG90 typical values
SERVO_MIN_US = 500           # 0 degrees (fully closed)
SERVO_MAX_US = 1500          # 90 degrees (fully open)
SERVO_FREQ = 50              # Standard servo frequency (Hz)
SERVO_MAX_DEG = 90           # Max angle (0 = closed, 90 = open)

# PIR detection
PIR_TIMEOUT_MS = 5000        # Max time between first/second sensor trigger
PIR_STABILIZE_S = 30         # Seconds to let PIR sensors warm up at boot

# Timing
TEMP_INTERVAL_MS = 2000      # DS18B20 read interval (needs ~750ms conversion)

# ── SMART AUTOMATION TUNING ─────────────────────────────────────────
# These constants control how aggressively the register reacts to
# temperature error and room occupancy.  Tweak them for your model
# house — a smaller space responds faster, so lower gain may be fine.
DEADBAND_C = 0.5             # Ignore error within ±0.5 °C of target
GAIN_PER_DEGREE = 15.0       # Servo degrees per °C of error
OCC_EMPTY_SCALE = 0.3        # Scale when room is empty (save energy)
OCC_BASE = 0.35              # Occupancy multiplier intercept
OCC_PER_PERSON = 0.25        # Extra multiplier per occupant
OCC_MAX_SCALE = 1.5          # Cap the occupancy multiplier
AIR_MODE_HISTORY = 30        # Temp readings to keep for trend analysis
AIR_MODE_MIN_READINGS = 5    # Need at least this many before deciding
AIR_MODE_WINDOW_S = 60       # Min seconds of history before switching
AIR_MODE_THRESHOLD_C = 0.3   # Min delta to flip heating/cooling

# ── HARDWARE SETUP ───────────────────────────────────────────────────

# DS18B20 temperature sensor (1-Wire bus)
ow_pin = Pin(DS18B20_PIN)
ow_bus = onewire.OneWire(ow_pin)
ds_sensor = ds18x20.DS18X20(ow_bus)
ds_roms = []  # Will hold discovered sensor ROM addresses

# PIR sensors
pir_outside = Pin(PIR_OUTSIDE_PIN, Pin.IN)
pir_inside = Pin(PIR_INSIDE_PIN, Pin.IN)

# SG90 servo
servo_pwm = PWM(Pin(SERVO_PIN))
servo_pwm.freq(SERVO_FREQ)


# ── STATE ────────────────────────────────────────────────────────────
current_temp_c = 0.0         # Celsius from DS18B20
occupancy = 0                # Number of people in the room
is_occupied = False          # True if occupancy > 0
servo_position = 45          # Degrees (0-90), 45 = half open
local_mode = True            # If True, Pico manages servo on its own
target_temp = 22.0           # Target temp for local control (Celsius)

# Air mode — auto-detected from temperature trends
air_mode = "cooling"         # "cooling" or "heating"
_temp_history = []           # [(ticks_ms, temp_c), ...] for trend analysis

# PIR detection state (internal)
_pir_first_sensor = None     # Which PIR triggered first (1 or 2)
_pir_start_time = 0          # When the first sensor triggered
_pir_armed = False           # True when both sensors are LOW and ready
_pir_prev1 = 0               # Previous outside PIR value
_pir_prev2 = 0               # Previous inside PIR value


# ── DS18B20 FUNCTIONS ────────────────────────────────────────────────
def ds18b20_init():
    """Scan the 1-Wire bus and find the DS18B20 sensor."""
    global ds_roms
    ds_roms = ds_sensor.scan()
    if ds_roms:
        print(json.dumps({
            "node": NODE_ID,
            "event": "ds18b20_found",
            "count": len(ds_roms),
        }))
    else:
        print(json.dumps({
            "node": NODE_ID,
            "event": "ds18b20_not_found",
        }))


def ds18b20_start_conversion():
    """
    Start a temperature conversion on all DS18B20 sensors.
    The conversion takes up to 750ms at 12-bit resolution.
    Call this, then read the result after at least 750ms.
    """
    if ds_roms:
        try:
            ds_sensor.convert_temp()
        except onewire.OneWireError:
            pass


def ds18b20_read_temp():
    """
    Read the temperature from the first DS18B20 on the bus.
    Must be called at least 750ms after ds18b20_start_conversion().
    Returns temperature in Celsius, or None on failure.
    """
    if not ds_roms:
        return None
    try:
        return ds_sensor.read_temp(ds_roms[0])
    except (onewire.OneWireError, IndexError):
        return None


# ── PIR OCCUPANCY FUNCTIONS ──────────────────────────────────────────

def pir_check():
    """
    Non-blocking PIR entry/exit detection.
    Two PIR sensors straddle a doorway. The order they trigger in
    determines direction:
      outside (PIR 1) first → inside (PIR 2) second = person entering
      inside (PIR 2) first → outside (PIR 1) second = person leaving
    Both sensors must return LOW before re-arming for the next event.
    Call this every pass through the main loop.
    """
    global occupancy, is_occupied
    global _pir_first_sensor, _pir_start_time, _pir_armed
    global _pir_prev1, _pir_prev2

    s1 = pir_outside.value()
    s2 = pir_inside.value()
    now = time.ticks_ms()

    # Rising-edge detection
    trigger1 = s1 == 1 and _pir_prev1 == 0
    trigger2 = s2 == 1 and _pir_prev2 == 0

    # Both sensors must be LOW to re-arm
    if not _pir_armed and _pir_first_sensor is None:
        if s1 == 0 and s2 == 0:
            _pir_armed = True

    if _pir_armed:
        if _pir_first_sensor is None:
            # Waiting for the first trigger
            if trigger1 and trigger2:
                # Simultaneous — ignore
                _pir_armed = False
            elif trigger1:
                _pir_first_sensor = 1
                _pir_start_time = now
            elif trigger2:
                _pir_first_sensor = 2
                _pir_start_time = now

        else:
            # Waiting for the second trigger
            if _pir_first_sensor == 1 and trigger2:
                # Outside then inside → person entered
                occupancy += 1
                is_occupied = True
                _pir_first_sensor = None
                _pir_armed = False

            elif _pir_first_sensor == 2 and trigger1:
                # Inside then outside → person left
                if occupancy > 0:
                    occupancy -= 1
                is_occupied = occupancy > 0
                _pir_first_sensor = None
                _pir_armed = False

            elif time.ticks_diff(now, _pir_start_time) > PIR_TIMEOUT_MS:
                # Took too long — ignore
                _pir_first_sensor = None
                _pir_armed = False

    _pir_prev1 = s1
    _pir_prev2 = s2


# ── SERVO HELPERS (SG90) ─────────────────────────────────────────────
def set_servo(degrees):
    """Set the SG90 servo to a position between 0 and 90 degrees."""
    global servo_position
    degrees = max(0, min(SERVO_MAX_DEG, degrees))
    servo_position = degrees
    pulse_us = SERVO_MIN_US + (degrees / SERVO_MAX_DEG) * (SERVO_MAX_US - SERVO_MIN_US)
    period_us = 1_000_000 / SERVO_FREQ
    duty = int((pulse_us / period_us) * 65535)
    servo_pwm.duty_u16(duty)


def servo_off():
    """Stop sending PWM signal to prevent SG90 jitter when idle."""
    servo_pwm.duty_u16(0)


# ── SMART LOCAL CONTROL ──────────────────────────────────────────────

def record_temp():
    """
    Append the current temperature to the trend history.
    Called each time the DS18B20 delivers a fresh reading.
    """
    global _temp_history
    if current_temp_c is None:
        return
    _temp_history.append((time.ticks_ms(), current_temp_c))
    if len(_temp_history) > AIR_MODE_HISTORY:
        _temp_history = _temp_history[-AIR_MODE_HISTORY:]


def detect_air_mode():
    """
    Determine whether the air flowing through the ducts is hot or cold
    by watching the temperature trend while the register is open.

    Logic:
      - Only analyze when the servo has been at least partially open
        (< 10° open means barely any airflow to measure).
      - Compare the oldest and newest readings in the history window.
        If temp rose  → hot air   ("heating")
        If temp fell  → cold air  ("cooling")
      - A small change (< threshold) is ignored to avoid noise flips.
    """
    global air_mode

    # Need the register open enough for duct air to influence temp
    if servo_position < 10:
        return

    if len(_temp_history) < AIR_MODE_MIN_READINGS:
        return

    oldest_time, oldest_temp = _temp_history[0]
    newest_time, newest_temp = _temp_history[-1]

    elapsed_ms = time.ticks_diff(newest_time, oldest_time)
    if elapsed_ms < AIR_MODE_WINDOW_S * 1000:
        return  # not enough time span yet

    delta = newest_temp - oldest_temp

    if delta > AIR_MODE_THRESHOLD_C:
        air_mode = "heating"
    elif delta < -AIR_MODE_THRESHOLD_C:
        air_mode = "cooling"
    # else: too small to tell — keep current mode


def local_control():
    """
    Smart proportional thermostat.

    The register opening is proportional to the temperature error
    (how far the room is from target) and scaled by occupancy (more
    people → more aggressive response).

    Air-mode awareness:
      In COOLING mode (cold air in ducts):
        Room too hot  → open register  (let cold air in)
        Room too cold → close register (stop cold air)
      In HEATING mode (hot air in ducts):
        Room too cold → open register  (let hot air in)
        Room too hot  → close register (stop hot air)

    The air mode is auto-detected by detect_air_mode().
    """
    if not local_mode:
        return

    if current_temp_c is None:
        return

    # ── Error: positive = too hot, negative = too cold ───────────
    error = current_temp_c - target_temp

    # ── Dead band — don't react to tiny fluctuations ─────────────
    if abs(error) <= DEADBAND_C:
        return  # hold current position

    # ── Proportional base angle from temperature error ───────────
    base_angle = min(abs(error) * GAIN_PER_DEGREE, 90.0)

    # ── Occupancy scaling ────────────────────────────────────────
    #    Empty room → low scale (save energy).
    #    Each additional occupant raises the multiplier.
    if occupancy == 0:
        occ_scale = OCC_EMPTY_SCALE
    else:
        occ_scale = min(OCC_BASE + occupancy * OCC_PER_PERSON,
                        OCC_MAX_SCALE)

    angle = min(base_angle * occ_scale, 90.0)

    # ── Direction: does opening the register help or hurt? ───────
    #    "want_air" is True when the duct air moves the room toward
    #    the target (cooling air when too hot, heating air when cold).
    want_air = ((air_mode == "cooling" and error > 0) or
                (air_mode == "heating" and error < 0))

    if want_air:
        new_pos = int(angle)
    else:
        new_pos = 0   # duct air makes it worse — shut the register

    set_servo(new_pos)
    time.sleep_ms(300)
    servo_off()


# ── SERIAL COMMAND PROCESSING (USB to Pi 4) ──────────────────────────
def build_status():
    """Build a full status response dict with all sensor data."""
    temp_f = None
    if current_temp_c is not None:
        temp_f = round(current_temp_c * 9 / 5 + 32, 1)

    return {
        "node": NODE_ID,
        "temp_c": round(current_temp_c, 2) if current_temp_c is not None else None,
        "temp_f": temp_f,
        "occupied": is_occupied,
        "occupants": occupancy,
        "servo_pos": servo_position,
        "local_mode": local_mode,
        "target_temp_c": target_temp,
        "air_mode": air_mode,
    }


def send_response(data):
    """Send a JSON response over USB serial to the Pi 4."""
    try:
        msg = json.dumps(data) + "\n"
        sys.stdout.write(msg)
    except Exception:
        pass


def process_command(raw):
    """Parse and execute a JSON command from the Pi 4."""
    global local_mode, target_temp

    try:
        cmd = json.loads(raw.strip())
    except (ValueError, TypeError):
        send_response({"error": "invalid_json", "node": NODE_ID})
        return

    action = cmd.get("action", "")

    if action == "get_status":
        send_response(build_status())

    elif action == "set_servo":
        pos = cmd.get("position", 90)
        local_mode = False  # Pi 4 is taking over servo control
        set_servo(pos)
        time.sleep_ms(300)  # Let SG90 reach position
        servo_off()
        send_response({
            "node": NODE_ID,
            "status": "ok",
            "servo_pos": servo_position,
        })

    elif action == "set_target":
        target_temp = cmd.get("temp_c", 22.0)
        local_mode = True   # Switch back to autonomous control
        send_response({
            "node": NODE_ID,
            "status": "ok",
            "target_temp_c": target_temp,
        })

    elif action == "set_mode":
        local_mode = cmd.get("local", True)
        send_response({
            "node": NODE_ID,
            "status": "ok",
            "local_mode": local_mode,
        })

    elif action == "ping":
        send_response({"node": NODE_ID, "status": "pong"})

    else:
        send_response({"error": "unknown_action", "node": NODE_ID})


# ── USB SERIAL POLLER ────────────────────────────────────────────────
poller = select.poll()
poller.register(sys.stdin, select.POLLIN)
serial_buffer = ""


def check_serial():
    """Non-blocking check for incoming commands from the Pi 4."""
    global serial_buffer

    events = poller.poll(0)  # 0 = non-blocking
    if not events:
        return

    for _, event in events:
        if event & select.POLLIN:
            char = sys.stdin.read(1)
            if char == "\n" or char == "\r":
                if serial_buffer.strip():
                    process_command(serial_buffer)
                serial_buffer = ""
            else:
                serial_buffer += char


# ── TESTING FUNCTIONS ────────────────────────────────────────────────
#
# Use these from Thonny's REPL to test each sensor individually,
# without the Pi 4 connected. Stop the running script (Ctrl+C in
# Thonny), then import and call:
#
#   from pico_node import *
#   test_temp()          # one-shot temperature reading
#   test_pir()           # watch PIR occupancy for 30 seconds
#   test_servo(45)       # move servo to 45 degrees
#   test_sweep()         # sweep servo 0 → 90 → 0
#   test_auto()          # watch the smart automation decide in real time
#   test_all()           # interactive loop: prints everything,
#                          type a number to move the servo, 'q' to quit
#
 
def test_temp():
    """
    One-shot DS18B20 temperature reading.
    Prints the result in both Celsius and Fahrenheit.
    """
    print("Scanning 1-Wire bus...")
    ds18b20_init()
    if not ds_roms:
        print("ERROR: No DS18B20 found. Check wiring on GP22 + pull-up.")
        return
 
    print("Starting conversion (750ms)...")
    ds18b20_start_conversion()
    time.sleep_ms(800)
    temp = ds18b20_read_temp()
    if temp is not None:
        temp_f = round(temp * 9 / 5 + 32, 1)
        print(f"Temperature: {temp:.2f} C / {temp_f} F")
    else:
        print("ERROR: Conversion failed. Sensor may be wired incorrectly.")
 
 
def test_pir(duration_s=30):
    """
    Watch PIR occupancy for the given number of seconds.
    Prints occupancy changes and sensor states.
    """
    print(f"Monitoring PIR sensors for {duration_s}s...")
    print("PIR sensors stabilizing (wait for 'ready')...")
    print(f"  PIR 1 (outside): GP{PIR_OUTSIDE_PIN}")
    print(f"  PIR 2 (inside):  GP{PIR_INSIDE_PIN}")
    print("-" * 50)

    # Let PIRs stabilize
    time.sleep(PIR_STABILIZE_S)
    print("PIR sensors ready. Walk through the doorway.")

    global _pir_prev1, _pir_prev2
    _pir_prev1 = pir_outside.value()
    _pir_prev2 = pir_inside.value()

    start = time.ticks_ms()
    last_print = 0
    prev_occ = occupancy

    while time.ticks_diff(time.ticks_ms(), start) < duration_s * 1000:
        pir_check()

        # Print on change or every 2 seconds
        now = time.ticks_ms()
        if occupancy != prev_occ:
            elapsed = time.ticks_diff(now, start) // 1000
            direction = "ENTERED" if occupancy > prev_occ else "LEFT"
            print(f"[{elapsed}s] >>> {direction} — occupancy: {occupancy}")
            prev_occ = occupancy
            last_print = now

        elif time.ticks_diff(now, last_print) >= 2000:
            elapsed = time.ticks_diff(now, start) // 1000
            print(f"[{elapsed}s] occupancy: {occupancy}  "
                  f"PIR1={pir_outside.value()} PIR2={pir_inside.value()}")
            last_print = now

        time.sleep_ms(20)

    print("-" * 50)
    print(f"Done. Final occupancy: {occupancy}")
    

def test_auto(target_f=72, duration_s=120):
    """
    Watch the smart automation make decisions in real time.
    Shows temperature error, occupancy scaling, air mode, and
    the resulting servo position every 2 seconds. Walk through
    the PIR doorway during the test to see occupancy affect the
    servo angle live.

    Args:
        target_f:    Target temperature in Fahrenheit (default 72)
        duration_s:  How long to run in seconds (default 120)

    Run from Thonny's REPL:
      from pico_node import *
      test_auto()              # defaults: 72°F target, 2 minutes
      test_auto(68, 180)       # 68°F target, 3 minutes
    """
    global current_temp_c, target_temp, local_mode
    global _pir_prev1, _pir_prev2, _temp_history

    # Set target from Fahrenheit input
    target_temp = round((target_f - 32) * 5 / 9, 1)
    local_mode = True
    _temp_history = []  # fresh history for air mode detection

    print("=" * 55)
    print("  SMART AUTOMATION TEST")
    print(f"  Target: {target_f}°F ({target_temp}°C)")
    print(f"  Duration: {duration_s}s")
    print(f"  Walk through the PIR doorway to change occupancy")
    print("=" * 55)

    # Init sensors
    ds18b20_init()
    if not ds_roms:
        print("ERROR: No DS18B20 found. Check wiring.")
        return

    # PIR stabilization
    print("PIR sensors stabilizing...")
    time.sleep(PIR_STABILIZE_S)
    _pir_prev1 = pir_outside.value()
    _pir_prev2 = pir_inside.value()
    print("Sensors ready. Automation running.\n")

    start = time.ticks_ms()
    last_print = 0
    last_temp_start = 0
    waiting_for_temp = False
    prev_servo = servo_position

    while time.ticks_diff(time.ticks_ms(), start) < duration_s * 1000:
        now = time.ticks_ms()

        # ── DS18B20: async two-phase read ────────────────────────
        if not waiting_for_temp:
            if time.ticks_diff(now, last_temp_start) >= TEMP_INTERVAL_MS:
                ds18b20_start_conversion()
                waiting_for_temp = True
                last_temp_start = now
        else:
            if time.ticks_diff(now, last_temp_start) >= 750:
                reading = ds18b20_read_temp()
                if reading is not None:
                    current_temp_c = reading
                    record_temp()
                    detect_air_mode()
                waiting_for_temp = False

                # Let the automation decide
                local_control()

        # ── PIR: check occupancy ─────────────────────────────────
        pir_check()

        # ── Print status every 2 seconds ─────────────────────────
        if time.ticks_diff(now, last_print) >= 2000:
            last_print = now
            elapsed = time.ticks_diff(now, start) // 1000

            if current_temp_c is not None:
                temp_f = round(current_temp_c * 9 / 5 + 32, 1)
                error = current_temp_c - target_temp
                error_dir = "HOT" if error > 0 else "COLD" if error < 0 else "OK"

                # Show what the automation is thinking
                if occupancy == 0:
                    occ_scale = OCC_EMPTY_SCALE
                else:
                    occ_scale = min(OCC_BASE + occupancy * OCC_PER_PERSON,
                                    OCC_MAX_SCALE)

                moved = ""
                if servo_position != prev_servo:
                    moved = f"  <- was {prev_servo}"
                    prev_servo = servo_position

                print(f"[{elapsed:3d}s] {temp_f}F  err:{error:+.1f}C ({error_dir})  "
                      f"occ:{occupancy} x{occ_scale:.2f}  "
                      f"air:{air_mode}  -> servo:{servo_position} deg{moved}")
            else:
                print(f"[{elapsed:3d}s] waiting for temperature...")

        time.sleep_ms(10)

    servo_off()
    print()
    print("=" * 55)
    print(f"Done. Final state:")
    print(f"  Servo:     {servo_position} deg")
    print(f"  Air mode:  {air_mode}")
    print(f"  Occupancy: {occupancy}")
    print("=" * 55)
 
 
def test_servo(degrees=45):
    """
    Move the SG90 servo to a specific angle (0-90).
    Holds for 1 second, then releases the PWM signal.
    """
    degrees = max(0, min(SERVO_MAX_DEG, degrees))
    print(f"Moving servo to {degrees} degrees...")
    set_servo(degrees)
    time.sleep(1)
    servo_off()
    print(f"Done. Servo at {degrees} degrees, PWM released.")
 
 
def test_sweep():
    """
    Sweep the SG90 servo from 0 to 180 and back in 10-degree steps.
    Useful for verifying the full range of motion.
    """
    print("Sweeping servo: 0 → 90 → 0")
    for deg in range(0, 91, 10):
        print(f"  {deg}°", end="")
        set_servo(deg)
        time.sleep_ms(200)
    print()
    for deg in range(90, -1, -10):
        print(f"  {deg}°", end="")
        set_servo(deg)
        time.sleep_ms(200)
    print()
    servo_off()
    print("Sweep complete.")
 
 
def test_all():
    """
    Interactive test mode. Prints all sensor data every 2 seconds.
    Type a number (0-180) and press Enter to move the servo.
    Type 'q' and press Enter to quit.
 
    Run from Thonny's REPL:
      from pico_node import *
      test_all()
    """
    global current_temp_c
 
    print("=" * 50)
    print("  INTERACTIVE TEST MODE")
    print("  Type a number (0-90) to move the servo")
    print("  Type 'q' to quit")
    print("=" * 50)
 
    # Init sensors
    ds18b20_init()
 
    # Set up non-blocking input
    test_poller = select.poll()
    test_poller.register(sys.stdin, select.POLLIN)
    input_buf = ""
 
    last_print = 0
    last_temp_start = 0
    waiting_for_temp = False
 
    while True:
        now = time.ticks_ms()
 
        # ── Check for user input (non-blocking) ─────────────────
        events = test_poller.poll(0)
        if events:
            for _, event in events:
                if event & select.POLLIN:
                    char = sys.stdin.read(1)
                    if char in ("\n", "\r"):
                        cmd = input_buf.strip()
                        input_buf = ""
                        if cmd.lower() == "q":
                            servo_off()
                            print("\nTest mode exited.")
                            return
                        try:
                            angle = int(cmd)
                            angle = max(0, min(SERVO_MAX_DEG, angle))
                            print(f"\n>>> Servo → {angle}°")
                            set_servo(angle)
                            time.sleep_ms(400)
                            servo_off()
                        except ValueError:
                            if cmd:
                                print(f"\n>>> Unknown: '{cmd}' (enter 0-90 or 'q')")
                    else:
                        input_buf += char
 
        # ── DS18B20: async read ──────────────────────────────────
        if not waiting_for_temp:
            if time.ticks_diff(now, last_temp_start) >= 2000:
                ds18b20_start_conversion()
                waiting_for_temp = True
                last_temp_start = now
        else:
            if time.ticks_diff(now, last_temp_start) >= 750:
                reading = ds18b20_read_temp()
                if reading is not None:
                    current_temp_c = reading
                waiting_for_temp = False
 
        # ── PIR: check occupancy ─────────────────────────────────
        pir_check()

        # ── Print status every 2 seconds ─────────────────────────
        if time.ticks_diff(now, last_print) >= 2000:
            last_print = now
            temp_f = round(current_temp_c * 9 / 5 + 32, 1) if current_temp_c else "?"
            temp_c = round(current_temp_c, 2) if current_temp_c else "?"

            print()
            print(f"--- {NODE_ID} @ {time.ticks_ms() // 1000}s ---")
            print(f"  Temp:    {temp_c} C / {temp_f} F")
            print(f"  Servo:   {servo_position}°")
            occ_str = "occupied" if is_occupied else "empty"
            print(f"  Room:    {occ_str} ({occupancy} occupant{'s' if occupancy != 1 else ''})")

            print(f"  (enter 0-90 for servo, 'q' to quit)")
 
        time.sleep_ms(10)
        

# ── MAIN LOOP ────────────────────────────────────────────────────────
def main():
    global current_temp_c

    print(json.dumps({"node": NODE_ID, "status": "booted"}))

    # Initialize DS18B20 — scan the 1-Wire bus for sensors
    ds18b20_init()

    # Set servo to default position
    set_servo(servo_position)
    time.sleep_ms(500)
    servo_off()

    # Let PIR sensors stabilize after power-on (they fire false
    # triggers for ~30s while the pyroelectric elements settle).
    print("PIR sensors stabilizing...")
    time.sleep(PIR_STABILIZE_S)
    print("PIR sensors ready.")

    # Seed the previous-state variables so the first loop pass
    # doesn't see a false rising edge.
    global _pir_prev1, _pir_prev2
    _pir_prev1 = pir_outside.value()
    _pir_prev2 = pir_inside.value()

    last_temp_read = 0
    temp_conversion_pending = False
    conversion_start_time = 0

    while True:
        now = time.ticks_ms()

        # ── Check for Pi 4 commands (non-blocking) ───────────────
        check_serial()

        # ── DS18B20: two-phase read (start conversion, wait, read)
        #    The DS18B20 needs ~750ms to complete a conversion at
        #    12-bit resolution. We start it, then read on the next
        #    pass after 750ms have elapsed. This keeps the main
        #    loop non-blocking — PIR and serial still get serviced.
        if not temp_conversion_pending:
            if time.ticks_diff(now, last_temp_read) >= TEMP_INTERVAL_MS:
                ds18b20_start_conversion()
                temp_conversion_pending = True
                conversion_start_time = now
        else:
            if time.ticks_diff(now, conversion_start_time) >= 750:
                reading = ds18b20_read_temp()
                if reading is not None:
                    current_temp_c = reading
                    record_temp()          # feed trend history
                    detect_air_mode()      # update heating/cooling
                temp_conversion_pending = False
                last_temp_read = now

                # Run thermostat logic right after getting a fresh temp
                if local_mode:
                    local_control()

        # ── PIR: check for entry/exit events every pass ──────────
        pir_check()

        time.sleep_ms(10)  # Small yield to avoid tight-looping


if __name__ == "__main__":
    main()

