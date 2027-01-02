"""
Drive statistics: what remains of a drive after its video and logs are deleted. One short line for each recording, with the distance,
the time engaged, overrides and warnings. No positions, no roads. It is never sent anywhere by itself, only Local Link reads it.

minute.py         what is needed from the small log of one minute
recordings.py     puts the minutes together, keeps the lines and adds them up
statisticsd.py    the process: evaluates new recordings while the car is off
link.py           for Local Link: the totals, and lines of drives from before

The rules are the same as on the local connect server, so both show the same numbers.
"""
from pathlib import Path

FOLDER = Path("/data/drive_statistics")
OFF, ON, OVERRIDE = 0, 1, 2
HANDS = ("steer", "gas", "brake")
