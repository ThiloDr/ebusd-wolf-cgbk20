# ebus-monitor – Wolf CGB-K-20 Rohdaten-Dekoder für ebusd

Python-Skript zur Live-Auswertung des [ebusd](https://github.com/john30/ebusd)-Logfiles.
Es dekodiert Rohframes der Wolf CGB-K-20 Gasheizung mit SM1-Solarmodul und publiziert
die Messwerte als MQTT-Topics.

Die Dekodierungen sind vollständig eigenentwickelt durch Rohdaten-Analyse und Abgleich
mit der Wolf Link Pro Anzeige – ohne öffentlich verfügbare Framedokumentation für dieses
Gerät. Der Code ist als Community-Beitrag für andere Wolf-CGB-Nutzer gedacht.

---

## Hardware

| Gerät | Funktion |
|---|---|
| Wolf CGB-K-20 | Gasbrennwertkessel |
| Wolf SM1 | Solarmodul (Kollektorkreis) |
| Wolf BM1 | Bedienmodul |
| Wolf Link Pro (WLP) | Netzwerkinterface |
| eBUS Adapter V5 (EAJ/john30) | eBUS-zu-USB/TCP Adapter |

---

## eBUS-Adressen

| Gerät | Master | Slave |
|---|---|---|
| CGB (primär) | 30 | 35 |
| CGB (sekundär) | 03, 10 | 08 |
| SM1 Solar | 07 | 0c |
| BM1 Bedienmodul | 71 | 76 |
| Wolf Link Pro | f1 | f6 |
| EAJ Adapter | 31 | 36 |

---

## Funktionsweise

Das Skript liest das ebusd-Logfile kontinuierlich (tail-artig) und wertet drei Frame-Typen aus:

| Frame-Typ | Bedeutung | Beispiel |
|---|---|---|
| **MS** (Master→Slave) | ebusd fragt Wert ab, Slave antwortet | ebusd (ff) → BM1 (76) |
| **BC** (Broadcast) | Gerät sendet Wert unaufgefordert an alle | CGB/WLP → alle |
| **MM** (Master→Master) | Direkte Kommunikation zwischen zwei Masters | CGB → WLP |

Jedes Signal ist als Hex-Header-Muster definiert. Wird ein passender Frame erkannt,
werden die relevanten Bytes/Nibbles extrahiert, skaliert und per MQTT publiziert –
jedoch nur bei Wertänderung.

---

## Implementierte Signale

### Solar (SM1)

Die Solardaten werden von ebusd beim BM1 (Slave 76) abgefragt, wo der SM1 seine
Werte hinterlegt.

| Signal | MQTT Topic | Frame | Dekodierung | Status |
|---|---|---|---|---|
| Kollektortemperatur | `solar/kollektortemp` | MS ff→76 | signed 16-bit LE × 0.1 → °C | ✅ |
| Rücklauftemperatur | `solar/ruecklauftemp` | MS ff→76 | unsigned 16-bit LE × 0.1 → °C | ✅ |
| Warmwassertemperatur | `solar/warmwassertemp` | MS ff→76 | unsigned 16-bit LE × 0.1 → °C | ✅ |
| Solarkreispumpe | `solar/pumpe` | MS ff→76 | `0a00`/`0f00` → 1 (ein), `0000` → 0 (aus) | ✅ |

### Heizung (CGB-K-20)

| Signal | MQTT Topic | Frame | Dekodierung | Status |
|---|---|---|---|---|
| Vorlauftemperatur (Ist) | `heizung/vorlauftemp` | BC von 03 | Nibbles [6,7] × 0.5 → °C | ✅ |
| Vorlauf-Solltemperatur | `heizung/vorlaufsolltemp` | MM 03→f1 | Nibbles [1,2] → °C | ✅ |
| Rücklauftemperatur | `heizung/ruecklauftemp` | MS ff→08 | unsigned 16-bit LE × 0.1 → °C | ✅ |
| Speichertemperatur | `heizung/speichertemp` | MS ff→08 | unsigned 16-bit LE × 0.1 → °C | ✅ |
| Raumtemperatur | `heizung/raumtemp` | MS ff→35 | Nibbles [3,4] × 0.1 → °C | ✅ |
| Außentemperatur | `heizung/aussentemp` | MS ff→35 | signed 16-bit LE × 0.1 → °C | ✅ |
| PWM-Pumpe | `heizung/pwm_pumpe` | MS ff→08 | Nibbles [3,4] → % | ✅ |
| Betriebsart | `heizung/betriebsart` | BC von f1 | Nibble-Rohwert | ✅ |
| **Flamme** | `heizung/flamme` | MM 10→03 | Nibbles [11,12]: `10`/`20`→0, `11`→2, sonst→1 | ⚠️ |
| **Dreiwegeventil** | `heizung/3wegeventil` | BC von f1 | Nibbles [5,6]: `80`/`b3`/`cd`→1, `9a`→2 | ⚠️ |

> **⚠️ Noch unverifiziert:** `heizung/flamme` und `heizung/3wegeventil` basieren auf
> plausiblen Rohdaten-Beobachtungen, wurden aber noch nicht vollständig gegen die
> Wolf Link Pro Anzeige verifiziert. Die Nibble-Werte und das Mapping sind als
> Arbeitshypothese zu verstehen – Feedback willkommen.

---

## Konfiguration

Verbindungsparameter werden über Umgebungsvariablen gesetzt. Am einfachsten in der
Systemd-Unit-Datei (`/etc/systemd/system/ebusmonitor.service`):

```ini
[Service]
Environment="MQTT_BROKER=localhost"
Environment="MQTT_PORT=1883"
Environment="MQTT_USER=mqtt_thilo"
Environment="MQTT_PASS=<passwort>"
```

Nach Änderungen:

```bash
sudo systemctl daemon-reload
sudo systemctl restart ebusmonitor
```

---

## Deployment

```bash
# Skript übertragen
scp EbusMonitor.py pi@<raspi-ip>:~/ebus-monitor/

# Service neu starten
ssh pi@<raspi-ip> "sudo systemctl restart ebusmonitor"
```

---

## Abhängigkeiten

```
pip install paho-mqtt
```

Python ≥ 3.8.

---

## Verwandte Projekte

- [ebusd von john30](https://github.com/john30/ebusd) – der eBUS-Daemon, der die Rohframes loggt und dieses Skript erst ermöglicht
