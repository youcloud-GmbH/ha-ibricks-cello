# iBricks Cello V2 für Home Assistant

[English](README.md)

Diese Integration unterstützt ausschliesslich die Wandschalter **iBricks Cello V2** mit Display und vier physischen Tasten. Damit steuerst du Leuchten, Storen und Raumthermostate über Home Assistant. Der Cello Touch besitzt die dafür benötigte lokale REST-Schnittstelle nicht. Einrichtung und Betrieb laufen lokal über dein WLAN. Ein myiBricks-Konto oder eine Cloud-Verbindung brauchst du dafür nicht.

| Funktion am Cello | Darstellung in Home Assistant |
| --- | --- |
| Relais oder Dimmer | Eine Leuchte pro Ausgang mit Ein/Aus-Zustand, bei Dimmern zusätzlich mit Helligkeitsregler. Das eingebaute Nachtlicht ist standardmässig deaktiviert. |
| Store oder Rollo | Eine Store pro aktivem Kanal. 0 % bedeutet geschlossen, 100 % offen. Die verfügbaren Bedienelemente richten sich nach den Befehlen und der Kalibrierung des Kanals. |
| Raumthermostat | Isttemperatur, Solltemperatur und die vom aktiven Regler gemeldeten Heiz- oder Kühlmodi. Unterstützt das Gerät die Sollwertvorgabe, lassen sich 16 bis 28 °C in Schritten von 0,5 °C einstellen. |
| Zentralbefehle | «Alles aus», «Alle Storen auf» und «Alle Storen ab» sind standardmässig deaktivierte Schalter. Beim Einschalten senden sie den jeweiligen Befehl einmal und springen wieder auf «Aus». |

## Jeden Cello V2 mit dem WLAN verbinden

Für jeden Schalter, der noch nicht in deinem Heim-WLAN ist, gehst du mit dem Handy direkt zum Schalter.

1. Halte die beiden unteren Tasten mindestens drei Sekunden lang gedrückt und wähle auf dem Display **Handy koppeln**.
2. Scanne den ersten QR-Code, um das Handy mit dem temporären WLAN des Schalters zu verbinden. Meldet das Handy «Kein Internet», bleib verbunden. Scanne den zweiten QR-Code, um die lokale Einrichtungsseite zu öffnen.
3. Tippe auf **Jetzt erledigen**, wähle dein Heim-WLAN und gib das WLAN-Passwort ein. Tippe auf **Speichern** und dann auf **Neu starten**. Die Registrierung bei der myiBricks-Cloud kannst du überspringen.

Wiederhole das bei den übrigen Schaltern. Sobald sie im WLAN sind, kann Home Assistant sie erkennen. [Bebilderte Anleitung von iBricks](https://www.ibricks.ch/cellov2webmanual)

## Kompatibilität

Benötigt Home Assistant Core 2026.8.0 oder neuer. Getestet mit Core 2026.8.0 und 2026.11.3. Bei einem Cello 2S erscheinen beide aktiven Storenkanäle einzeln. Ein 2R1H mit aktivem Heizungsregler liefert seine Relais als Leuchten und den Raumthermostat. Welche Funktionen ein Modul bietet, liest die Integration direkt über dessen lokale REST-Schnittstelle aus. Home Assistant muss das Modul unter seiner privaten IPv4-Adresse per HTTP erreichen können. Zum Prüfen kannst du `http://<cello-ip>/rest` für den Zustand und `http://<cello-ip>/help` für die unterstützten Befehle öffnen.

<!-- ha-marketplace:exclude-start -->

## Installation

[iBricks Cello im eigenen Home Assistant Marketplace öffnen](https://my.home-assistant.io/redirect/marketplace_repository/?owner=youcloud-GmbH&repository=ha-ibricks-cello&category=integration)

Öffne in Home Assistant ab 2026.11 **Einstellungen → Marketplace (Marktplatz)**. Falls die Suche nach **iBricks Cello** keinen Treffer liefert, füge unter **Über Link hinzufügen** das Repository `youcloud-GmbH/ha-ibricks-cello` hinzu. Verbinde GitHub, falls du dazu aufgefordert wirst. Öffne die Integration und wähle **Installieren**. Starte Home Assistant neu, falls es dich dazu auffordert. [Marketplace-Anleitung](https://www.home-assistant.io/integrations/marketplace/#custom-repositories)

Unter Home Assistant 2026.8 bis 2026.10 kannst du das Projekt in HACS als benutzerdefiniertes Repository vom Typ **Integration** hinzufügen. [In HACS öffnen](https://my.home-assistant.io/redirect/hacs_repository/?owner=youcloud-GmbH&repository=ha-ibricks-cello&category=integration)

Für die manuelle Installation kopierst du `custom_components/ibricks_cello` aus diesem Repository in den Ordner `custom_components` deines Home-Assistant-Konfigurationsverzeichnisses. Starte Home Assistant anschliessend neu.

<!-- ha-marketplace:exclude-end -->

## Cellos einrichten

1. Öffne **Einstellungen → Geräte & Dienste → Integration hinzufügen**, wähle **iBricks Cello** und bestätige die automatische Erkennung. Diesen Schritt brauchst du pro Installation nur einmal.
2. Auf der Geräteseite eines erkannten Cellos findest du seine Entitäten. Dort kannst du bei Bedarf das Nachtlicht oder einzelne Zentralbefehle aktivieren. Möchtest du die Zentralbefehle im ganzen Haus nur einmal anzeigen, aktiviere sie bei einem einzigen Cello.

Home Assistant erfährt die aktuelle IP-Adresse über DHCP oder über aktive Client-Tracker einer vorhandenen UniFi-Integration. Die Gerätekennung aus der REST-Antwort muss zur beobachteten MAC-Adresse passen. Dadurch bleiben die Entitäten auch nach einem IP-Wechsel demselben Cello zugeordnet. Fehlt ein Modul, wähle **Integration hinzufügen → iBricks Cello** erneut und suche seine MAC-Adresse in der Liste beobachteter Geräte. Fehlt es auch dort, prüfe, ob Home Assistant DHCP-Meldungen oder den UniFi-Client sieht und das Modul im Netzwerk erreicht.

## Licht schalten

Home Assistant kann Relais-, Dimmer- und einfache Storenbefehle sofort senden, wenn es den Cello in den letzten drei Sekunden bestätigt hat und die IP-Adresse weiterhin eindeutig zur MAC-Adresse passt. Andernfalls prüft HA das Gerät vor dem Senden. Bei widersprüchlicher Zuordnung blockiert es den Befehl.

Bei Relais und Dimmern übernimmt HA den Gerätestatus aus der Befehlsantwort, wenn sie vollständig ist und den gewünschten Zustand bestätigt. Bei leerer, unvollständiger oder veralteter Antwort fragt HA den Status separat ab. Sobald der vorherige Befehl bestätigt ist, kann der nächste Tastendruck am selben Cello verarbeitet werden.

## Storenhöhe und Lamellenneigung

Der Cello meldet die Höhe in `act_pos` und die Lamellenstellung in `act_lam`. Home Assistant fragt den Zustand im Ruhezustand etwa alle zwei Sekunden ab, während einer gemeldeten Fahrt etwa jede Sekunde. Bei 2S und 1R1S1H mit Firmware 1.1.2920 rechnet die Integration den gemeldeten Schliessgrad in Prozent offen um.

Für Zwischenhöhen nutzt die Integration die gemeldete Position, die kalibrierten Fahrzeiten und die Befehle Auf, Ab und Stopp. Ein Neigungsregler setzt eine gültige Neigungsrückmeldung, Öffnungs- und Schliesszeiten der Lamellen von jeweils höchstens zehn Sekunden und dieselben drei Befehle voraus. Die Integration bewegt die Lamellen für die berechnete Dauer und liest die erreichte Stellung zurück. Bei kurzen Bewegungen beeinflusst die WLAN-Laufzeit die Genauigkeit. Fehlt ein Regler, prüfe die Kalibrierung dieses Kanals am Cello.

## Apple Home (optional)

Wenn du die Geräte auch in Apple Home bedienen möchtest, gib ihre Entitäten über die HomeKit Bridge von Home Assistant frei. [Anleitung zur HomeKit Bridge](https://www.home-assistant.io/integrations/homekit/)

## Umstieg von 1.x

Ab Version 2.x werden Relais als native Leuchten eingerichtet. Die bisherigen Auf/Stopp- und Ab/Stopp-Taster werden durch Storen-Entitäten ersetzt. Passe Automationen an, die alte Schalter oder Taster ansprechen. Einfache «Schalter als Leuchte»-Helfer ohne Invertierung können mit ihrer bisherigen Leuchten-ID übernommen werden. Hast du das frühere MAC-basierte YAML-Relaispaket eingerichtet, entferne darin die Konfiguration für jene Cellos, die diese Integration übernehmen soll.

## Fehler melden

Nenne Cello-Modell, Firmware, Home-Assistant-Version und den betroffenen Kanal oder Befehl. Falls ein Statusbeispiel nötig ist, reicht der betroffene Kanal mit anonymisierten Kennungen. Eine vollständige `/rest`-Antwort kann WLAN-Name, Gerätekennung und Hauscode enthalten. [Problem melden](https://github.com/youcloud-GmbH/ha-ibricks-cello/issues)

## Lizenz

Copyright © 2026 youcloud GmbH. Das Projekt steht unter GPL-3.0-only. [Lizenztext](LICENSE)
