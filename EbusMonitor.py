#!/usr/bin/env python3
import os
import time
import re
import paho.mqtt.client as mqtt
from typing import Callable, Optional, Dict, Any, List, Union

# === Konfiguration ===
LOGFILE = "/usr/local/var/log/ebusd.log"

MQTT_BROKER = os.environ.get("MQTT_BROKER", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MQTT_USER = os.environ.get("MQTT_USER", "mqtt_thilo")
MQTT_PASS = os.environ.get("MQTT_PASS", "")
MQTT_QOS = 0
MQTT_RETAIN = False  # bewusst False lassen

POLL_SLEEP = 0.2
FILE_MISSING_SLEEP = 0.5
ERROR_SLEEP = 1.0
MQTT_RETRY_SLEEP = 5.0

# === Hilfsfunktionen ===
HEX_RE = re.compile(r"[0-9a-fA-F]+")
MS_LINE_RE = re.compile(
    r"received MS cmd:\s*([0-9a-fA-F]+)\s*/\s*([0-9a-fA-F]+)",
    re.IGNORECASE,
)
BC_LINE_RE = re.compile(
    r"received BC cmd:\s*([0-9a-fA-F]+)",
    re.IGNORECASE,
)
MM_LINE_RE = re.compile(
    r"received MM cmd:\s*([0-9a-fA-F]+)",
    re.IGNORECASE,
)


def only_hex(s: str) -> str:
    m = HEX_RE.findall(s or "")
    return "".join(m).lower()


def last4_le_to_int(payload_hex: str) -> Optional[int]:
    """Letzte 4 Nibbles als unsigned 16-bit (Little Endian) interpretieren."""
    h = only_hex(payload_hex)
    if not h:
        return None
    if len(h) % 2 == 1:
        h = "0" + h
    if len(h) < 4:
        h = h.zfill(4)
    tail4 = h[-4:]
    lo = tail4[:2]
    hi = tail4[2:]
    try:
        return int(hi + lo, 16)
    except ValueError:
        return None


def last4_le_to_signed_temp_0d1(payload_hex: str) -> Optional[float]:
    """
    Letzte 4 Nibbles als signed 16-bit (Little Endian) interpretieren und *0.1 skalieren.
    Beispiel:
      payload '02ecff' -> tail 'ecff' -> LE: 0xffec -> -20 -> -2.0°C
      payload '029600' -> tail '9600' -> LE: 0x0096 -> 150 -> 15.0°C
    """
    h = only_hex(payload_hex)
    if not h:
        return None
    if len(h) % 2 == 1:
        h = "0" + h
    if len(h) < 4:
        h = h.zfill(4)
    tail4 = h[-4:]
    lo = tail4[:2]
    hi = tail4[2:]
    try:
        raw = int(hi + lo, 16)
    except ValueError:
        return None
    if raw >= 0x8000:
        raw -= 0x10000
    return round(raw * 0.1, 1)


def nibbles_after(
    header_hex: str,
    frame_hex: str,
    nibble_positions: List[int],
) -> Optional[str]:
    header = only_hex(header_hex)
    frame = only_hex(frame_hex)
    idx = frame.find(header)
    if idx < 0:
        return None
    start = idx + len(header)
    chars = []
    for pos in nibble_positions:
        i = start + (pos - 1)
        if i < 0 or i >= len(frame):
            return None
        chars.append(frame[i])
    return "".join(chars)


def solar_pump_status_from_payload(payload_hex: str) -> Optional[int]:
    h = only_hex(payload_hex)

    if "0a00" in h or "0f00" in h:
        return 1
    if "0000" in h or h.endswith("000") or h.endswith("0000"):
        return 0

    if len(h) % 2 == 1:
        h = "0" + h
    if len(h) >= 4:
        tail4 = h[-4:]
        if tail4 in ("0a00", "0f00"):
            return 1
        if tail4 == "0000":
            return 0

    if h in ("02000", "020000"):
        return 0
    if h in ("020a00", "020f00"):
        return 1

    return None


# === Signal-Registry ===
Signal = Dict[str, Any]

SIGNALS: Dict[str, Signal] = {
    # --- Solar ---
    "solar.kollektortemperatur": {
        "topic": "solar/kollektortemp",
        "source": "MS",
        "header": "ff76502203d62a0a",
        "extract": {"type": "custom", "decoder": last4_le_to_signed_temp_0d1},
    },
    "solar.solarkreispumpe": {
        "topic": "solar/pumpe",
        "source": "MS",
        "header": "ff765022035ef802",
        "extract": {"type": "custom", "decoder": solar_pump_status_from_payload},
    },
    "solar.ruecklauftemperatur": {
        "topic": "solar/ruecklauftemp",
        "source": "MS",
        "header": "ff76502203bafb02",
        "extract": {"type": "payload_last4_le", "scale": 0.1},
    },
    "solar.warmwassertemperatur": {
        "topic": "solar/warmwassertemp",
        "source": "MS",
        "header": "ff7650220332290a",
        "extract": {"type": "payload_last4_le", "scale": 0.1},
    },

    # --- Heizung ---
    "heizung.betriebsart": {
        "topic": "heizung/betriebsart",
        "source": "BC",
        "header": "f1fe050308010",
        "extract": {
            "type": "nibble_after_header",
            "nibble": 1,
        },
    },
    "heizung.vorlauftemperatur": {
        "topic": "heizung/vorlauftemp",
        "source": "BC",
        "header": "03fe050308010",
        "extract": {
            "type": "nibbles_after_header",
            "nibbles": [6, 7],
            "scale": 0.5,
        },
    },
    "heizung.raumtemperatur": {
        "topic": "heizung/raumtemp",
        "source": "MS",
        "header": "ff35502203ec1100",
        "extract": {
            "type": "payload_nibbles",
            "nibbles": [3, 4],
            "scale": 0.1,
        },
    },
    "heizung.aussentemperatur": {
        "topic": "heizung/aussentemp",
        "source": "MS",
        "header": "ff35502203740c00",
        # FIX: nicht 8-bit signed, sondern 16-bit signed Little Endian *0.1
        "extract": {"type": "custom", "decoder": last4_le_to_signed_temp_0d1},
    },
    "heizung.ruecklauftemperatur": {
        "topic": "heizung/ruecklauftemp",
        "source": "MS",
        "header": "ff08502203241600",
        "extract": {"type": "payload_last4_le", "scale": 0.1},
    },

    "heizung.vorlaufsolltemperatur": {
        "topic": "heizung/vorlaufsolltemp",
        "source": "MM",
        "header": "03f108000800",
        "extract": {
            "type": "nibbles_after_header",
            "nibbles": [1, 2],
            "scale": 1.0,
        },
    },

    "heizung.flamme": {
        "topic": "heizung/flamme",
        "source": "MM",
        "header": "1003080008",
        "extract": {
            "type": "nibbles_after_header",
            "nibbles": [11, 12],
            "map": {
                "10": 0,
                "20": 0,
                "11": 2,
            },
            "default": 1,
        },
    },

    "heizung.pwm_pumpe": {
        "topic": "heizung/pwm_pumpe",
        "source": "MS",
        "header": "ff085022036d6d01",
        "extract": {"type": "payload_nibbles", "nibbles": [3, 4], "scale": 1.0},
    },
    "heizung.speichertemperatur": {
        "topic": "heizung/speichertemp",
        "source": "MS",
        "header": "ff08502203cc0e00",
        "extract": {"type": "payload_last4_le", "scale": 0.1},
    },

    "heizung.dreiwegeventil": {
        "topic": "heizung/3wegeventil",
        "source": "BC",
        "header": "f1fe080008",
        "extract": {
            "type": "nibbles_after_header",
            "nibbles": [5, 6],
            "map": {
                "80": 1,
                "b3": 1,
                "cd": 1,
                "9a": 2,
            },
            "default": 1,
        },
    },
}

_last_values: Dict[str, Any] = {k: None for k in SIGNALS.keys()}

# === MQTT Setup ===
client = mqtt.Client()
client.username_pw_set(MQTT_USER, MQTT_PASS)
client.reconnect_delay_set(min_delay=1, max_delay=30)


def on_disconnect(client, userdata, rc):
    print(f"MQTT disconnected: rc={rc}")


client.on_disconnect = on_disconnect


def ensure_mqtt_connected() -> None:
    while True:
        try:
            client.connect(MQTT_BROKER, MQTT_PORT, 60)
            client.loop_start()
            print("MQTT connected")
            return
        except Exception as e:
            print(f"MQTT connect failed: {e}")
            time.sleep(MQTT_RETRY_SLEEP)


ensure_mqtt_connected()


def publish(topic: str, value: Any) -> None:
    try:
        client.publish(topic, value, qos=MQTT_QOS, retain=MQTT_RETAIN)
    except Exception as e:
        print(f"MQTT publish failed on {topic}: {e}")


# === Dekodierer ===
DecodedValue = Optional[Union[float, int, str]]


def decode_signal(sig_key: str, ms_match=None, bc_match=None, mm_match=None) -> DecodedValue:
    sig = SIGNALS[sig_key]
    extract = sig.get("extract", {})
    header = sig["header"]

    # --- MS ---
    if sig["source"] == "MS" and ms_match:
        frame_hex = only_hex(ms_match.group(1))
        payload_hex = only_hex(ms_match.group(2))
        if header not in frame_hex:
            return None

        t = extract["type"]
        if t == "payload_last4_le":
            raw = last4_le_to_int(payload_hex)
            if raw is None:
                return None
            return round(raw * extract.get("scale", 1.0), 1)

        elif t == "payload_nibbles":
            nibbles = extract["nibbles"]
            ph = only_hex(payload_hex)
            if len(ph) < max(nibbles):
                if len(ph) % 2 == 1:
                    ph = "0" + ph
                ph = ph.zfill(max(nibbles))
            try:
                chars = "".join(ph[i - 1] for i in nibbles)
                val = int(chars, 16)
            except Exception:
                return None
            return round(val * extract.get("scale", 1.0), 1)

        elif t == "custom":
            dec: Callable[[str], DecodedValue] = extract["decoder"]
            return dec(payload_hex)

        else:
            return None

    # --- BC ---
    if sig["source"] == "BC" and bc_match:
        frame_hex = only_hex(bc_match.group(1))
        if header not in frame_hex:
            return None

        t = extract["type"]
        if t == "nibble_after_header":
            pos = extract["nibble"]
            nib = nibbles_after(header, frame_hex, [pos])
            if nib is None:
                return None
            nib = nib.lower()

            mapping = extract.get("map")
            if mapping is not None:
                return mapping.get(nib, None)

            return nib

        elif t == "nibbles_after_header":
            npos = extract["nibbles"]
            chars = nibbles_after(header, frame_hex, npos)
            if chars is None:
                return None
            chars = chars.lower()

            mapping = extract.get("map")
            if mapping is not None:
                default = extract.get("default", 3)
                return mapping.get(chars, default)

            try:
                val = int(chars, 16)
            except Exception:
                return None
            scale = extract.get("scale", 1.0)
            return round(val * scale, 1)

        elif t == "custom":
            dec: Callable[[str], DecodedValue] = extract["decoder"]
            return dec(frame_hex)

        else:
            return None

    # --- MM ---
    if sig["source"] == "MM" and mm_match:
        frame_hex = only_hex(mm_match.group(1))
        if header not in frame_hex:
            return None

        t = extract["type"]
        if t == "nibbles_after_header":
            npos = extract["nibbles"]
            chars = nibbles_after(header, frame_hex, npos)
            if chars is None:
                return None
            chars = chars.lower()

            mapping = extract.get("map")
            if mapping is not None:
                default = extract.get("default", None)
                return mapping.get(chars, default)

            try:
                val = int(chars, 16)
            except Exception:
                return None
            scale = extract.get("scale", 1.0)
            return round(val * scale, 1)

        elif t == "custom":
            dec: Callable[[str], DecodedValue] = extract["decoder"]
            return dec(frame_hex)

        else:
            return None

    return None


# === Robustes Tailen der Logdatei ===
def tail_log() -> None:
    f = None
    current_inode = None
    last_pos = 0

    while True:
        try:
            if not os.path.exists(LOGFILE):
                if f is not None:
                    try:
                        f.close()
                    except Exception:
                        pass
                    f = None
                current_inode = None
                last_pos = 0
                time.sleep(FILE_MISSING_SLEEP)
                continue

            st = os.stat(LOGFILE)

            # Erstes Öffnen oder Datei ersetzt/rotiert
            if f is None or current_inode != st.st_ino:
                if f is not None:
                    try:
                        f.close()
                    except Exception:
                        pass

                f = open(LOGFILE, "r", encoding="utf-8", errors="ignore")
                current_inode = st.st_ino

                # Bei neuem Open ans Ende gehen, damit keine alten Logs erneut publiziert werden
                f.seek(0, os.SEEK_END)
                last_pos = f.tell()
                print(f"Opened log file {LOGFILE} (inode={current_inode})")

            # copytruncate / truncate erkennen
            elif st.st_size < last_pos:
                try:
                    f.seek(0)
                    last_pos = 0
                    print(f"Detected truncate on {LOGFILE}, rewinding to start")
                except Exception:
                    try:
                        f.close()
                    except Exception:
                        pass
                    f = None
                    current_inode = None
                    last_pos = 0
                    time.sleep(POLL_SLEEP)
                    continue

            line = f.readline()

            if not line:
                last_pos = f.tell()
                time.sleep(POLL_SLEEP)
                continue

            last_pos = f.tell()

            if "received unknown" in line:
                continue

            ms_match = MS_LINE_RE.search(line)
            bc_match = BC_LINE_RE.search(line)
            mm_match = MM_LINE_RE.search(line)

            if not ms_match and not bc_match and not mm_match:
                continue

            for key, sig in SIGNALS.items():
                if sig["source"] == "MS" and not ms_match:
                    continue
                if sig["source"] == "BC" and not bc_match:
                    continue
                if sig["source"] == "MM" and not mm_match:
                    continue

                value = decode_signal(
                    key,
                    ms_match=ms_match,
                    bc_match=bc_match,
                    mm_match=mm_match,
                )
                if value is None:
                    continue

                if _last_values[key] != value:
                    _last_values[key] = value
                    publish(sig["topic"], value)

        except KeyboardInterrupt:
            print("Stopped by user")
            break
        except Exception as e:
            print(f"tail_log error: {e}")
            try:
                if f is not None:
                    f.close()
            except Exception:
                pass
            f = None
            current_inode = None
            last_pos = 0
            time.sleep(ERROR_SLEEP)

    try:
        if f is not None:
            f.close()
    except Exception:
        pass


# === Einstiegspunkt ===
if __name__ == "__main__":
    tail_log()
