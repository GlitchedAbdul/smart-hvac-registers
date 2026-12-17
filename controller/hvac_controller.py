"""
HVAC Controller - Pi 4 Side
============================
Manages serial communication with all Pico nodes.
Each Pico is connected via USB and appears as /dev/ttyACMx.

To identify which serial port maps to which room, plug the Picos in
one at a time and check `ls /dev/ttyACM*`, then update ROOM_MAP below.

Dependencies:
  pip install pyserial

Usage:
  This module is imported by the Discord bot. You can also run it
  standalone for testing:
    python3 hvac_controller.py
"""

import serial
import json
import time
import threading
from typing import Optional


# ── CONFIG ───────────────────────────────────────────────────────────
# Map room names to their Pico's serial port.
# Update these paths based on your setup.
ROOM_MAP = {
    "room1": "/dev/ttyACM0",
    "room2": "/dev/ttyACM1",
    "room3": "/dev/ttyACM2",
}

BAUD_RATE = 115200
SERIAL_TIMEOUT = 2  # seconds to wait for a response
POLL_INTERVAL = 5   # seconds between automatic status polls


class PicoNode:
    """Represents a single Pico connected over USB serial."""

    def __init__(self, room_id: str, port: str):
        self.room_id = room_id
        self.port = port
        self.serial_conn: Optional[serial.Serial] = None
        self.lock = threading.Lock()

        # Last known state
        self.last_status = {
            "temp_c": None,
            "temp_f": None,
            "occupied": None,
            "occupants": 0,
            "servo_pos": None,
            "local_mode": True,
            "target_temp_c": None,
            "air_mode": "cooling",
        }
        self.connected = False
        self.last_update = 0

    def connect(self) -> bool:
        """Open the serial connection to the Pico."""
        try:
            self.serial_conn = serial.Serial(
                self.port,
                BAUD_RATE,
                timeout=SERIAL_TIMEOUT,
            )
            # Flush any boot messages
            time.sleep(0.5)
            self.serial_conn.reset_input_buffer()
            self.connected = True
            print(f"[{self.room_id}] Connected on {self.port}")
            return True
        except serial.SerialException as e:
            print(f"[{self.room_id}] Connection failed on {self.port}: {e}")
            self.connected = False
            return False

    def disconnect(self):
        """Close the serial connection."""
        if self.serial_conn and self.serial_conn.is_open:
            self.serial_conn.close()
        self.connected = False

    def _send_command(self, command: dict) -> Optional[dict]:
        """Send a JSON command and wait for a JSON response."""
        if not self.connected or not self.serial_conn:
            return None

        with self.lock:
            try:
                msg = json.dumps(command) + "\n"
                self.serial_conn.reset_input_buffer()
                self.serial_conn.write(msg.encode("utf-8"))
                self.serial_conn.flush()

                # Read response (with timeout set on the Serial object)
                raw = self.serial_conn.readline().decode("utf-8").strip()
                if not raw:
                    return None

                return json.loads(raw)

            except (serial.SerialException, json.JSONDecodeError, OSError) as e:
                print(f"[{self.room_id}] Command error: {e}")
                self.connected = False
                return None

    def get_status(self) -> Optional[dict]:
        """Request current sensor data and servo state from the Pico."""
        resp = self._send_command({"action": "get_status"})
        if resp and "temp_c" in resp:
            self.last_status.update(resp)
            self.last_update = time.time()
        return resp

    def set_servo(self, degrees: int) -> Optional[dict]:
        """Command the Pico to set its servo to a specific angle."""
        return self._send_command({
            "action": "set_servo",
            "position": max(0, min(90, degrees)),
        })

    def set_target_temp(self, temp_c: float) -> Optional[dict]:
        """Set the target temperature for the Pico's local control."""
        return self._send_command({
            "action": "set_target",
            "temp_c": temp_c,
        })

    def set_mode(self, local: bool) -> Optional[dict]:
        """Switch between local (autonomous) and remote control."""
        return self._send_command({
            "action": "set_mode",
            "local": local,
        })

    def ping(self) -> bool:
        """Check if the Pico is responsive."""
        resp = self._send_command({"action": "ping"})
        return resp is not None and resp.get("status") == "pong"


class HVACController:
    """Manages all Pico nodes and provides a unified interface."""

    def __init__(self, room_map: dict = None):
        self.room_map = room_map or ROOM_MAP
        self.nodes: dict[str, PicoNode] = {}
        self._poll_thread: Optional[threading.Thread] = None
        self._running = False

    def connect_all(self):
        """Initialize and connect to all configured Pico nodes."""
        for room_id, port in self.room_map.items():
            node = PicoNode(room_id, port)
            self.nodes[room_id] = node
            node.connect()

    def disconnect_all(self):
        """Disconnect all nodes."""
        self._running = False
        if self._poll_thread:
            self._poll_thread.join(timeout=5)
        for node in self.nodes.values():
            node.disconnect()

    def reconnect_node(self, room_id: str) -> bool:
        """Attempt to reconnect a specific node."""
        node = self.nodes.get(room_id)
        if not node:
            return False
        node.disconnect()
        time.sleep(1)
        return node.connect()

    # ── Data Retrieval ───────────────────────────────────────────────

    def get_room_status(self, room_id: str) -> Optional[dict]:
        """Get live status from a specific room's Pico."""
        node = self.nodes.get(room_id)
        if not node:
            return None
        status = node.get_status()
        if status:
            return status
        # Return cached data if live poll fails
        if node.last_status.get("temp_c") is not None:
            return {**node.last_status, "cached": True}
        return None

    def get_all_status(self) -> dict:
        """Get status from all rooms."""
        results = {}
        for room_id in self.nodes:
            results[room_id] = self.get_room_status(room_id)
        return results

    # ── Control ──────────────────────────────────────────────────────

    def set_register(self, room_id: str, degrees: int) -> Optional[dict]:
        """Set the register (servo) position for a room. 0=closed, 90=open."""
        node = self.nodes.get(room_id)
        if not node:
            return None
        return node.set_servo(degrees)

    def set_room_target(self, room_id: str, temp_c: float) -> Optional[dict]:
        """Set target temperature for a room's local control."""
        node = self.nodes.get(room_id)
        if not node:
            return None
        return node.set_target_temp(temp_c)

    def set_room_mode(self, room_id: str, local: bool) -> Optional[dict]:
        """Switch a room between local and remote control."""
        node = self.nodes.get(room_id)
        if not node:
            return None
        return node.set_mode(local)

    # ── Background Polling ───────────────────────────────────────────

    def start_polling(self, interval: int = POLL_INTERVAL):
        """Start a background thread that polls all nodes periodically."""
        self._running = True
        self._poll_thread = threading.Thread(
            target=self._poll_loop,
            args=(interval,),
            daemon=True,
        )
        self._poll_thread.start()

    def _poll_loop(self, interval: int):
        """Background loop: poll each node and attempt reconnection."""
        while self._running:
            for room_id, node in self.nodes.items():
                if not node.connected:
                    print(f"[{room_id}] Attempting reconnect...")
                    node.connect()
                    continue

                status = node.get_status()
                if status:
                    pass  # Data is cached in node.last_status automatically
                else:
                    print(f"[{room_id}] Poll failed, marking disconnected")
                    node.connected = False

            time.sleep(interval)

    # ── Convenience ──────────────────────────────────────────────────

    def list_rooms(self) -> list[str]:
        """Return list of configured room IDs."""
        return list(self.nodes.keys())

    def get_room_names(self) -> dict[str, bool]:
        """Return room names with their connection status."""
        return {
            room_id: node.connected
            for room_id, node in self.nodes.items()
        }


# ── STANDALONE TESTING ───────────────────────────────────────────────
if __name__ == "__main__":
    print("HVAC Controller - Standalone Test")
    print("=" * 40)

    controller = HVACController()
    controller.connect_all()

    connected = controller.get_room_names()
    print(f"\nConnection status: {connected}")

    for room_id in controller.list_rooms():
        print(f"\n--- {room_id} ---")
        status = controller.get_room_status(room_id)
        if status:
            print(f"  Temperature:  {status.get('temp_f')}°F / {status.get('temp_c')}°C")
            print(f"  Occupied:     {status.get('occupied')}")
            print(f"  Occupants:    {status.get('occupants', 0)}")
            print(f"  Servo:        {status.get('servo_pos')}°")
            print(f"  Air mode:     {status.get('air_mode', '?')}")
            print(f"  Local mode:   {status.get('local_mode')}")
        else:
            print("  No response")

    controller.disconnect_all()
