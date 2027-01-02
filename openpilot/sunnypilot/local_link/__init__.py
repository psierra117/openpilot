"""
Local Link (LocalLink): the local connect server's page shows the device and can change its settings. Off by default, and it can
only be turned on here on the device.

link.py      the process: tells the server about the device and asks whether somebody pressed something there
settings.py  the settings of settings_ui.json, with the rules evaluated here
backup.py    the values to back up, and putting them back
maps.py      sunnypilot's maps, the secure areas and the signs for junctions

The device only asks, nothing listens on it. It uses the pairing of local connect, so the same certificate check, and it only runs
while the car is off. An order is only valid for some seconds and is never kept for later. Every order is checked here again.
"""
PARAM = "LocalLink"

# Never shown, changed or backed up from outside: access to the device, where the drives go, and test modes that drive by themselves
KEPT_BACK = {
  PARAM, "CommaConnectEnabled", "ConnectPairingStatus", "ConnectPairNewServer", "ConnectService", "ConnectSyncStatus", "EnableCopyparty",
  "EnableGithubRunner", "JoystickDebugMode", "LateralManeuverMode", "LongitudinalManeuverMode", "SecOCKey", "SshEnabled",
}


class Refused(Exception):
  """The reason is a word the page knows"""
