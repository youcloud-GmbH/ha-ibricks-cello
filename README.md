# iBricks Cello V2 for Home Assistant

[Deutsch](README.de.md)

This integration supports **iBricks Cello V2** wall controllers with a display and four physical buttons. Home Assistant controls their lights, blinds and room thermostats over Wi-Fi. The integration uses the built-in REST interface, which the Cello Touch lacks. Setup and operation work over your local Wi-Fi without a myiBricks account or cloud connection.

| Cello function | What you get in Home Assistant |
| --- | --- |
| Relay or dimmer | One light per output, with on/off state and brightness on dimmers. The built-in night light is disabled by default. |
| Blind or shade | One cover per active channel. Position ranges from 0% (fully closed) to 100% (fully open). Available commands and calibration determine which controls appear. |
| Room thermostat | Measured temperature, setpoint and the heating or cooling modes reported by the active controller. If supported, the setpoint can be changed from 16 to 28 °C in 0.5 °C steps. |
| Room sensors | Separate sensors for reported room temperature (°C), relative humidity (%) and ambient brightness (Cello scale). Newly discovered sensors are disabled by default. Enable each measurement you want on the device page. A Cello that reports only these measurements can also be added. |
| Central commands | “All off”, “All blinds up” and “All blinds down” appear as switches, disabled by default. Turning one on sends the command once and the switch returns to off. |

## Connect each Cello V2 to Wi-Fi

For each switch that has not yet joined your home Wi-Fi, take your phone to the switch and follow these steps.

1. Hold both lower buttons for at least three seconds. Choose **Handy koppeln** (pair phone) on the display.
2. Scan the first QR code to join the switch’s temporary Wi-Fi. Stay connected if your phone reports that this network has no internet. Scan the second QR code to open the local setup page.
3. Tap **Jetzt erledigen**, choose your home Wi-Fi and enter its password. Select **Speichern**, then **Neu starten** to restart the switch. You can skip the myiBricks cloud registration.

Repeat for the other switches. Home Assistant can discover them once they are on the network. [Illustrated Cello V2 guide (German)](https://www.ibricks.ch/cellov2webmanual)

## Compatibility

Requires Home Assistant Core 2026.8.0 or later. Tested with Core 2026.8.0 and 2026.11.3. The local interface is part of the **V2 front panel**. The base module determines what is connected to it. [iBricks front panel comparison](https://www.ibricks.ch/hubfs/Vergleich%20Cello%20Oberfl%C3%A4chen.pdf?hsLang=de-ch)

| Base module | Hardware function | What Home Assistant can expose when the Cello reports the channel |
| --- | --- | --- |
| 1R1S1H | One switched circuit, one blind, room thermostat | A light, a cover and a climate entity |
| 2R1H | Two switched circuits, room thermostat | Up to two lights and a climate entity |
| 2S | Two independent blinds or shades | A cover for each active channel |
| S36TX | Switching circuit with an external push-button input | The relay output as a light |
| DIM | Mains light dimmer | A light with brightness control |
| HLK | Heating, cooling and ventilation controller | A climate entity for an active heating or cooling controller |
| LED12V | LED strips, including RGBW and tunable white | Brightness on each reported dimmer channel |
| DALI | Dimmer for DALI lighting | Brightness on each reported dimmer channel |

**RS485, DMX and MOD (Modbus)** are project-specific base modules. Standard relay, dimmer, cover, thermostat and sensor channels from their local REST interface use the same mapping. Custom bus addresses and functions need documentation for that installation. [iBricks catalogue, pp. 11–13](https://www.ibricks.ch/hubfs/Cello%20V2%20Katalog%20A4%20Short%20V1%20Web.pdf?hsLang=de-ch#page=11)

1R1S1H, 2R1H, 2S and S36TX modules have been identified in a physical installation. Automated tests additionally exercise sample DIM, LED12V and DALI responses that use the standard dimmer channel. For other combinations of hardware and firmware, check the actual module. Open `http://<cello-ip>/rest` to see its states and measurements, and `http://<cello-ip>/help` to see its commands. Home Assistant must be able to reach this private IPv4 address over HTTP.

<!-- ha-marketplace:exclude-start -->

## Installation

[Open iBricks Cello in your Home Assistant Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=youcloud-GmbH&repository=ha-ibricks-cello&category=integration)

In Home Assistant 2026.11 or later, open **Settings → Marketplace**. If you cannot find **iBricks Cello** by name, select **Add from link** and enter `youcloud-GmbH/ha-ibricks-cello`. Connect GitHub if prompted, then open the integration and select **Install**. Restart Home Assistant if prompted. [Marketplace instructions](https://www.home-assistant.io/integrations/marketplace/#custom-repositories)

On Home Assistant 2026.8 to 2026.10, open this project in HACS and add it as a custom repository of type **Integration**. [Open in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=youcloud-GmbH&repository=ha-ibricks-cello&category=integration)

For a manual installation, copy `custom_components/ibricks_cello` from this repository into the `custom_components` folder in your Home Assistant configuration directory, then restart Home Assistant.

<!-- ha-marketplace:exclude-end -->

## Discover your Cellos

1. Go to **Settings → Devices & services → Add integration**, choose **iBricks Cello** and confirm discovery. Do this once for the installation.
2. Open a discovered Cello to see its entities. You can enable individual room sensors, the night light and central commands on the device page. Updates preserve existing sensor settings. Enable central commands on just one Cello if you want one set of controls for the house.

Home Assistant learns the current IP from DHCP or from online client trackers in an existing UniFi integration. The Cello’s REST identity must match the observed MAC address. This lets entities follow a module when its DHCP address changes. If a module is missed, add **iBricks Cello** a second time and choose its MAC from the observed devices. If it is absent from that list, check DHCP visibility or the UniFi client tracker and verify that Home Assistant can reach the module.

## Switching lights

Home Assistant can send relay, dimmer and basic blind commands immediately when it has confirmed the Cello within the last three seconds and its IP address still maps to the same MAC address. Otherwise it verifies the device before sending. An address conflict blocks the command.

For relays and dimmers, a complete device response that confirms the requested state also updates Home Assistant. If the reply is empty, partial or shows the previous value, Home Assistant reads the status separately. The next tap on the same Cello can proceed as soon as the previous command is confirmed.

## Blind position and tilt

The Cello reports height in `act_pos` and slat tilt in `act_lam`. Home Assistant polls about every two seconds at rest and every second during reported travel. On 2S and 1R1S1H firmware 1.1.2920, the integration converts the device’s percentage closed to percentage open.

Intermediate height uses the reported position, calibrated travel times and the Cello’s up/down/stop commands. When you adjust the slider during travel, Home Assistant compares the new target with the reported opening. The blind keeps moving if the target is ahead and reverses if it has already passed it. If a stop has already been sent, the integration waits for confirmation before reversing.

A tilt control requires a valid tilt reading, calibrated opening and closing times of up to ten seconds each, and up/down/stop support. The integration drives the slats for the calculated time, then reads back the result. Wi-Fi latency affects short movements. If a slider is missing, check that channel’s calibration on the Cello.

## Apple Home (optional)

To use these devices in Apple Home, share their entities through Home Assistant’s HomeKit Bridge. [HomeKit Bridge setup](https://www.home-assistant.io/integrations/homekit/)

## Upgrading from 1.x

The 2.x integration exposes relay outputs as native lights and replaces the directional blind buttons with covers. Update automations that call the old switch or button entities. Existing Switch as X helpers keep working through their original Cello switch after the upgrade.

To replace a simple, non-inverted light helper, open **Settings → Devices & services → iBricks Cello** and choose **Configure** on the individual Cello. Select the helper and review the entity IDs before confirming. Its light keeps the same entity ID and settings, so automations using that light keep working. The wizard removes the selected helper, the old source switch and the separate native light listed in the preview. Update references to either removed entity. Repeat for any other helper you want to replace. Previously migrated lights need no action.

If you used the older MAC-based YAML relay package, remove its configuration for modules you want this integration to manage.

## Reporting a problem

Include your Cello model, firmware, Home Assistant version and the affected channel or command. If a status sample is needed, share only the relevant channel and redact identifiers. A full `/rest` response can contain the Wi-Fi name, device ID and house code. [Report an issue](https://github.com/youcloud-GmbH/ha-ibricks-cello/issues)

## License

Copyright © 2026 youcloud GmbH. The project is licensed under GPL-3.0-only. [License text](LICENSE)
