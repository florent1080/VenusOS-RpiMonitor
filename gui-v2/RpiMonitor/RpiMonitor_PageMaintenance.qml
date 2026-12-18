/*
** VenusOS-RpiMonitor: the "Maintenance" page, at the bottom of Settings > Devices > Raspberry Pi 5.
**
** gui-v2 adds it to the page of every device whose /ProductId is the one given to the plugin
** compiler (gui-v2/build.py): only the Raspberry Pi device of this package has it.
** Written for the plugin API of gui-v2 1.3.x (Venus OS v3.85): Victron.VenusOS types and
** DeviceListPluginPage, as gui-v2's examples/DeviceListExample. gui-v2 1.4.3 and later have a new
** plugin API (Victron.GuiPlugins) and would refuse this page: the build sets maxRequiredVersion so
** that they skip the plugin instead.
**
** Everything goes through the device's own D-Bus paths (src/controls.py), so the page works the same
** on the GX display and in the remote console (MQTT).
*/

import QtQuick
import QtQuick.Templates as T
import Victron.VenusOS

DeviceListPluginPage {
	id: root

	readonly property string bindPrefix: root.device.serviceUid

	//% "Maintenance"
	title: qsTrId("rpimonitor_maintenance")

	GradientListView {
		model: VisibleItemModel {
			ListSwitch {
				//% "Readings in the Switches pane"
				text: qsTrId("rpimonitor_show_info")
				//% "This device's readings as cards next to the switches"
				caption: qsTrId("rpimonitor_show_info_caption")
				dataItem.uid: root.bindPrefix + "/Pi/Controls/ShowInfo"
				writeAccessLevel: VenusOS.User_AccessType_User
				preferredVisible: dataItem.valid
			}

			ListSwitch {
				//% "LEDs"
				text: qsTrId("rpimonitor_leds")
				//% "Green activity LED and red power LED of the board"
				caption: qsTrId("rpimonitor_leds_caption")
				dataItem.uid: root.bindPrefix + "/Pi/Controls/Leds"
				writeAccessLevel: VenusOS.User_AccessType_User
				preferredVisible: dataItem.valid
			}

			ListSwitch {
				//% "CPU power saving"
				text: qsTrId("rpimonitor_cpu_powersave")
				//% "Processor at 1.5 GHz: less heat, a little slower"
				caption: qsTrId("rpimonitor_cpu_powersave_caption")
				dataItem.uid: root.bindPrefix + "/Pi/Controls/CpuPowerSave"
				writeAccessLevel: VenusOS.User_AccessType_User
				preferredVisible: dataItem.valid
			}

			SettingsListHeader {
				//% "Counters"
				text: qsTrId("rpimonitor_counters")
			}

			ListText {
				//% "Under-voltages"
				text: qsTrId("rpimonitor_undervoltages")
				dataItem.uid: root.bindPrefix + "/Pi/UnderVoltage/Total"
				preferredVisible: dataItem.valid
			}

			ListText {
				//% "Abrupt shutdowns"
				text: qsTrId("rpimonitor_abrupt_shutdowns")
				//% "Power cut, brown-out reset or hang"
				caption: qsTrId("rpimonitor_abrupt_shutdowns_caption")
				dataItem.uid: root.bindPrefix + "/Pi/Boot/AbruptShutdowns"
				preferredVisible: dataItem.valid
			}

			ListText {
				//% "Last abrupt shutdown"
				text: qsTrId("rpimonitor_last_abrupt_shutdown")
				//% "Last time seen running, to within 5 minutes"
				caption: qsTrId("rpimonitor_last_abrupt_shutdown_caption")
				dataItem.uid: root.bindPrefix + "/Pi/Boot/LastAbruptLoss"
				// in the GX device's time zone, like the clock of the GUI: a JS Date would be in the
				// process time zone (UTC on Venus OS); gui-v2 converts in ClockTime
				secondaryText: dataItem.valid
					? ClockTime.formatDeltaDate(dataItem.value - ClockTime.clockTime, "yyyy-MM-dd hh:mm")
					: ""
				preferredVisible: dataItem.valid
			}

			ListButton {
				//% "Reset counters"
				text: qsTrId("rpimonitor_reset_counters")
				secondaryText: CommonWords.reset
				writeAccessLevel: VenusOS.User_AccessType_User
				preferredVisible: resetItem.valid
				onClicked: Global.dialogLayer.open(confirmResetDialogComponent)

				VeQuickItem {
					id: resetItem
					uid: root.bindPrefix + "/Pi/Controls/ResetCounters"
				}

				Component {
					id: confirmResetDialogComponent

					ModalWarningDialog {
						//% "Reset the counters?"
						title: qsTrId("rpimonitor_reset_counters_question")
						//% "Under-voltages and abrupt shutdowns go back to 0. Boots are still counted."
						description: qsTrId("rpimonitor_reset_counters_description")
						dialogDoneOptions: VenusOS.ModalDialog_DoneOptions_OkAndCancel
						onClosed: {
							if (result === T.Dialog.Accepted) {
								resetItem.setValue(1)
							}
						}
					}
				}
			}

			SettingsListHeader {
				//% "System"
				text: qsTrId("rpimonitor_system")
			}

			// gui-v2's own reboot button: "Press 'OK' to reboot", then "Rebooting..."
			ListRebootButton { }
		}
	}
}
