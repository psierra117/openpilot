![](https://user-images.githubusercontent.com/47793918/233812617-beab2e71-57b9-479e-8bff-c3931347ca40.png)

## 🔧 About this fork
This is a personal, **unofficial** fork of sunnypilot `staging`. It is not supported by sunnypilot or comma.ai.

**Based on:** sunnypilot `staging` 2027.001.000, commit [`dc67ec86`](https://github.com/sunnypilot/sunnypilot/commit/dc67ec86f83f3ac3469100146ec1504edada4414) from 2026-12-30.

**Status:** experimental. Features of this fork that act on the driving or the controls are marked as such. It is developed and driven on one car, a Škoda Octavia Mk3 (MQB) with a comma four. Some features have not been tested on the road yet. You are responsible for the car at all times.

**Credit:** Speed Lock was created by [eyezenheim2](https://github.com/eyezenheim2/openpilot) (MIT license). All credit for the idea and the original code goes to them. This fork ports it to sunnypilot and adds more cautious rules, so problems here are not theirs.

### New settings
All of them are off by default, except the Speed-Up Helper. The experimental ones are in Developer, in the folders Cruise, Speed Limits, Buttons & Gear Selector and Visuals, on the device (additional settings) and in the sunnylink app. Each one turns a whole group of features on or off.

| Setting | What it does | Available on |
|---|---|---|
| **Speed Lock (Experimental)** | Hold the gas for 3 seconds and let go to keep that speed. Overrides the driving model's gentle slowing when no car is ahead. 40 to 112 km/h (25 to 70 mph). | openpilot longitudinal |
| **MQB Stock ACC Buttons (Experimental)** | The ACC buttons work like the original ACC: large and small steps, preselecting a speed, RESUME and SET. While Speed Limit Assist asks about a limit, only RESUME takes it, higher or lower. +, - and SET change the speed instead and decline the limit. For 2 seconds after it changed the set speed RESUME adds no step. - and SET brake with up to 0.5 (Relaxed), 0.7 (Standard) or 1.0 m/s² (Aggressive) down to the set speed, + and then - within 2 seconds with up to 1.0, 1.2 or 1.5 m/s². So does turning cruise on at least 10 km/h above the set speed. **On + Distance +/-** is for cars with two distance buttons: + follows further back, - closer. With **On** any distance button cycles through the driving personalities. | MQB, openpilot longitudinal |
| **Speed-Up Helper (Experimental)** | After a higher limit, +/RESUME or the gas pedal the car speeds up steadily to the set speed with up to 0.5 (Relaxed), 1.0 (Standard) or 1.6 m/s² (Aggressive) when the road is clear, also where the driving model would hesitate. Behind a car that is still far ahead it goes on and speeds up less and less until the set following distance, at most about 7 km/h faster than that car. It pauses behind a near or slower car, in curves and when the driving model really slows down, and goes on afterwards. Before a lower limit, a curve or a junction that the map knows it speeds up only as far as the car can then hold that speed for 20 (Relaxed), 15 (Standard) or 10 seconds (Aggressive), otherwise it holds the current speed. Not after a stop or a turn, or when the model took off more than about 10 km/h. When the car falls 5 to 25 km/h behind the set speed on a clear road, it speeds up again by itself and then holds the speed, but not if a car ahead or a curve took off more than about 10 km/h. Behind a car ahead that is gone it also speeds up again by itself if the speed limit here is known and at least the set speed. When off, the driving model alone decides how fast the car speeds up. | MQB, with the setting above |
| **Gear Selector Modes (Experimental)** | E drives Relaxed, D Standard and S Aggressive. In the manual gate the last one stays. The distance buttons then only change the following distance (1.25, 1.45 or 1.75 s), which is kept when the program changes. Moving the gear selector to the manual gate turns the steering off with a sound, also while cruise is on. Back in E, D or S it comes on again if it was on before. The shift paddles don't change anything. | MQB with automatic gearbox, openpilot longitudinal. The manual gate needs MADS and the powertrain CAN (gateway harness) |
| **Hypermiling in E (Experimental)** | Saves fuel while the gear selector is in E. Not faster than 100 km/h, also with a higher set speed. On hills from about 2 % the car gets slower instead of using more gas, down to 80 km/h, or 5 % below a lower set speed or limit. Downhill it gets faster again by rolling, or with the engine if there's no downhill within 10 seconds. The Speed-Up Helper works in E even if it's turned off (it needs MQB Stock ACC Buttons), with 1.0 m/s² up to 50 km/h and 0.8 m/s² from 80 km/h, because the engine is more efficient with a higher load. Pulling away is left to the driving model. Behind another car or a truck it keeps the following distance uphill, for the slipstream, but never gets closer than that distance. The slope is compared with GPS on every drive, because the measured one can be off. It rolls down to lower limits from the map that count without a question or that you have taken. It starts early enough to get there by rolling, up to 300 m before the normal braking, and brakes only if the car would otherwise pass the sign more than 5 km/h too fast (less below 60 km/h: 4 at 50, 1.6 at 30) or wouldn't be at the limit about 120 m behind it. Before curves and junctions that the map knows it also rolls for up to 150 m before it brakes as usual. With cruise on, the gearbox may open the clutch while the car gets as fast by rolling as cruise wants, as it does without cruise. Downhill it may get up to 3 % faster than the set speed, then it brakes back to it once and holds it for the rest of the hill. Whether it coasts is up to the car. How the car rolls, for example with more load, is learned on every drive. The gas pedal or D ends it. A green leaf below the speed limit shows that it's active, and a filled one that the car rolls with the clutch open, also without cruise. | MQB with automatic transmission, openpilot longitudinal |
| **Pause Cruise to Coast (Experimental)** | On the test car the gearbox kept the clutch closed while cruise was active. While the car may roll, the car's own cruise control is therefore switched to standby, as while you are on the gas pedal. openpilot stays engaged, but the cruise symbol in the cluster may go out meanwhile. Cruise is active again as soon as there's a car ahead or anything asks for more braking than rolling. Braking can then start up to 0.7 s later. | MQB, with Hypermiling in E |
| **Slow Down for Junctions (Experimental)** | Slows the car down for a junction before the driving model sees it, using the downloaded maps. To 30 km/h (20 mph) where the road ends, at give way signs and roundabouts, and with the turn signal on for the road you can turn into, up to 10 seconds ahead. Above 60 km/h the turn signal has to be on for 3 seconds, and not right after the other one: that is changing lanes or overtaking. To 20 km/h (12 mph) at stop signs. It brakes with about 1.0 (Relaxed), 1.2 (Standard) or 1.4 m/s² (Aggressive), 2 at most, and starts 250 m before the junction at the earliest: from 70 km/h that is about 120 to 165 m. Stopping, turning and other traffic are left to the driving model and you. The gas pedal, + or RESUME ends it for that junction. The comma four shows a junction sign meanwhile. Signs aren't in the maps, they are downloaded from [OpenStreetMap](https://www.openstreetmap.org/copyright) for the chosen country while the car is off. Junctions and signs missing there are missed. | MQB, openpilot longitudinal, needs sunnypilot's maps |
| **Assist Max Speed** | Speed Limit Assist never raises the set speed above this speed. | Speed Limit Assist |
| **Predictive Speed Limits (Experimental)** | Speed Limit Assist acts before the sign instead of behind it, using map data. How early depends on the driving personality. With MQB Stock ACC Buttons, RESUME takes the next limit before that: a lower one from 10 seconds before the gentle braking (0.5 m/s²) to the sign has to start, a higher one from 10 seconds before its sign. The car starts to speed up 2 to 2.5 seconds before the sign, and is above the old limit by a few km/h there. The comma four also shows a sign with the next speed limit and the distance to it. | Speed Limit Assist |
| **Distance Warning (Experimental)** | Shows two cars and "Increase Distance" when you are less than 0.9 seconds behind the car ahead for 3 seconds, from 60 km/h (37 mph). Also without cruise, without a sound. Not while the car is braking or while an alert is on the screen. | comma four |
| **Standstill Brake Alert (Experimental)** | Asks you to press the brake while the car is coming to a stop, for ACC with Follow to Stop. On MQB cars the instrument cluster asks for it as well, already below 5 km/h behind a standing car, like the original ACC. It does not hold the car. Resume is refused until the car rolls or you press the gas, because the ACC would fault. | MQB, PQ (to be tested), openpilot longitudinal |

### Recommended setup
To get speed limits that you accept with RESUME, on a Volkswagen Group car on the MQB platform:
1. openpilot controls gas and brake. Depending on the car that needs Alpha Longitudinal.
2. **MQB Stock ACC Buttons** on.
3. **Speed Limit** set to Assist.
4. sunnypilot's maps downloaded for your country.
5. **Predictive Speed Limits** on, to take limits before their sign.

Other brands don't get the MQB settings and confirm limits as in sunnypilot. The other settings work there too, but this fork hasn't been driven on any of them.

### Always active (Experimental)
* **Speed Limit Assist** changes the speed by itself from 70 km/h, sunnypilot does from 80 km/h. Below that, and when the set speed isn't the speed limit, it still asks. 50 mph is unchanged.
* **Large steps down from the map:** limits go down in steps. At 50 km/h or more in one step Speed Limit Assist always asks. At 60 km/h or more the map's limit is ignored until the car is at most 40 km/h faster than it.
* **Relaxed** follows at 1.75 s, further back than Standard.
* On MQB cars every distance button cycles through the driving personalities, not only one of them.
* On MQB cars the instrument cluster shows the following distance for 2 seconds after it changed or cruise was turned on, like the original ACC. 1.25, 1.45 and 1.75 s are steps 1, 3 and 5 of 5.
* On MQB cars with an analog instrument cluster, the car ahead moves closer and further away with the real time gap. It stands on the line of the chosen following distance at 1.25, 1.45 or 1.75 s. It is shown as soon as openpilot detects it, also while cruise is off.
* Smart Cruise Control brakes for curves as firmly as needed, up to 1.5 instead of 0.5 m/s², when it starts above 50 km/h. It aims at 2.5 instead of 2.0 m/s² of lateral acceleration.

### Settings after a bad contact (Experimental)
If the gateway harness isn't recognized at startup, for example because of a bad contact, sunnypilot deletes Alpha Longitudinal, Smart Cruise Control and Custom ACC Increments, and sets Speed Limit from Assist to Warning. On Volkswagen Group cars (not MEB) this fork keeps them. They have no effect on that drive, the original ACC is used, and they apply again after the next good start.

### Privacy
**Connect Service**, under Device in the additional settings on the comma four and in the sunnylink app, chooses where the drives go. They are always recorded on the device first.

| Service | What it does |
|---|---|
| **comma connect** | The default, as in sunnypilot: uploads drives and logs to comma and keeps a connection to its servers. |
| **local connect** | Sends them to your own server in your home network instead. Nothing is uploaded to comma. |
| **off** | They stay on the device, copy them over SSH. |

Drives recorded with local connect or off are not uploaded to comma later either, and neither are older ones that were still waiting when you switched. comma's servers can still ask for single files of them while comma connect is on.

**local connect** needs a server at home, for example on a NAS. It has its own repository: **[local-connect](https://github.com/psierra117/local-connect)**. It shows your drives with video, map and statistics in the browser.
1. Set up the server as described [there](https://github.com/psierra117/local-connect#set-up). It needs Docker.
2. Open its page, create your user and press **Pair comma** under Settings.
3. On the comma four, open **additional settings**, **Device**, set **Connect Service** to **local connect**, then tap **Pair New Server** and **find my server**. Or choose it under Device in the sunnylink app and turn on **Pair New Server**.
4. Both show a code. If it's the same, confirm it on the page.

How it works:
* **Pairing:** the server can be found for 10 minutes after you allowed it. If it isn't found, its IPv4 address can be entered on the comma four instead.
* If a drive has to be deleted on the device before it was sent, its small log stays, up to 2 GB or roughly 70 hours. So distance, map, speeds and overrides still reach the server later, just without video and recognized signs.
* A new server replaces the old one once it's confirmed, until then the drives still go to the old one. It only gets what hasn't been sent yet.
* It sends everything that was recorded, including the full videos and the logs, only while the car is off. The device needs power for that.
* It only sends on a Wi-Fi that isn't metered, if the server is in that same network and has the certificate it was paired with.
* **Bookmarks:** swipe left on the screen while driving. The server is told which minute it was, and that minute, the two before and the one after are sent first. What it does with them is up to the server, for example keeping them when it deletes old drives.
* The additional settings and the sunnylink app, under Device, show how many files are left and whether it's paired. When the storage is full, the oldest drives are deleted, sent or not, as in openpilot.
* Address and key stay on the device. They are not in the logs or backups and sunnylink can't read them. The two lines in the app go through sunnylink's servers, so they can tell for example whether the device is in your home Wi-Fi.

**Local Link (Experimental)**, under Developer: the page of your local connect server can then also show this device and change its settings, back them up and reload its maps. Off by default, and it can only be turned on here on the device.
It works while the car is off and the device is in your home Wi-Fi. The device asks the server every few seconds, nothing listens on the device. Every change is checked here again, and nothing is kept for later. SSH, ADB, pairing, GitHub keys, the connect service and the test modes can't be changed or backed up there. Everybody who can log in to the page can change the other settings.

**Drive statistics:** while the car is off, the device writes one short line for each recording to `/data/drive_statistics`: when, how long, how far, the time engaged, overrides and warnings, but no positions and no roads. It stays after the videos are deleted, 1000 drives take about 1 MB. It is never sent to comma or sunnylink. With Local Link the server gets it and adds the drives from before.

local connect and off don't stop every request to comma: the pairing status, notifications and GPS assistance data are still fetched, and so are maps and routes if navigation is on. sunnylink has its own settings.

**No Video at Military Sites & Airports**, under Toggles in the additional settings and in the sunnylink app, is off by default. No camera's video is recorded there. It stops within 15 m of such an area and when the car is about to enter one. The log is still written, and the cameras stay on because the driving model needs them.
* A red crossed-out video camera at the top right (comma four) says that no video is recorded because of such an area. It's also shown if the area file is missing or doesn't cover the place.
* Every start and stop of the video also starts a new recording. A second or two are missing in the log then.
* Until GPS works, the position where the last drive ended counts, and how far the car has driven since. If that was within about 1 km of such an area, video waits for GPS, which can take more than a minute. If the car was moved without the device, it can record there until GPS works.
* The areas come from [OpenStreetMap](https://www.openstreetmap.org/copyright) and can be incomplete. It's a help, not a guarantee: the rules of the site apply.
* This repository doesn't contain the areas. While the car is off and the device is online, it downloads them from OpenStreetMap for the country chosen for sunnypilot's maps: the first time, after choosing another country or updating the maps, and every 30 days. Germany, Austria and Switzerland come together, other countries with about 50 km around them. Outside, and without the areas, no video is recorded.
* **Secure Areas** below the switch, in the sunnylink app and on the comma four, shows the date, the countries and the number of the installed areas.
* OpenStreetMap gets the box around the country, not the position. On a metered connection only the first download is made.
* By hand: `python openpilot/sunnypilot/secure_areas/build_areas.py areas.npz --box SOUTH WEST NORTH EAST` on a computer, then copy the file to `/data/secure_areas/areas.npz`. A box that contains the chosen country is kept for updates.

### comma four
* **Additional settings:** the settings of the sunnylink app that the device has nowhere else, only while the car is off.
* **Confirming a speed limit:** "confirm with" next to the arrow, together with the speed limit sign. With MQB Stock ACC Buttons "RES" instead of the arrow.
* **The current speed limit** is always shown at the top left, unless the set speed is there or the Speed Limit mode is off. The map's next limit is to the right of it, with Predictive Speed Limits or when RESUME takes it now. The glow says what the car does with it, compared to its real speed (speedometers show a few percent more), with at least 2 km/h of room:
  * Green: 95 to 103 % of the limit.
  * Blue: slower, and speeding up to it.
  * White: slower, because of a car ahead, a curve or the driving model.
  * Yellow: faster.
  * Red, with a sound: brake yourself. Only on the way down to a new limit, when the car won't be slow enough at the sign or is still more than 10 % too fast behind it.
  * No glow: the limit doesn't count, because you declined it or chose another speed.
  * The texts "Set speed changed" and "Auto adjusting to speed limit" are gone, the sound stays.
* **"RES" on the next speed limit:** RESUME takes it now.
* **Screen saver:** shows your own logo from `/data/screensaver.png`, if there is one.

The panda safety code is unchanged.

## 🌞 What is sunnypilot?
[sunnypilot](https://github.com/sunnyhaibin/sunnypilot) is a fork of comma.ai's openpilot, an open source driver assistance system. sunnypilot offers the user a unique driving experience for over 300+ supported car makes and models with modified behaviors of driving assist engagements. sunnypilot complies with comma.ai's safety rules as accurately as possible.

## 💭 Join our Community Forum
Join the official sunnypilot community forum to stay up to date with all the latest features and be a part of shaping the future of sunnypilot!
* https://community.sunnypilot.ai/

## Documentation
https://docs.sunnypilot.ai/ is your one stop shop for everything from features to installation to FAQ about the sunnypilot

## 🚘 Running on a dedicated device in a car
First, check out this list of items you'll need to [get started](https://community.sunnypilot.ai/t/getting-started-using-sunnypilot-in-your-supported-car/251).

## Installation
Next, refer to the sunnypilot community forum for [installation instructions](https://community.sunnypilot.ai/t/read-before-installing-sunnypilot/254), as well as a complete list of [Recommended Branch Installations](https://community.sunnypilot.ai/t/recommended-branch-installations/235).

## 🎆 Pull Requests
We welcome both pull requests and issues on GitHub. Bug fixes are encouraged.

Pull requests should be against the most current `master` branch.

## 📊 User Data

By default, sunnypilot uploads the driving data to comma servers. You can also access your data through [comma connect](https://connect.comma.ai/).

sunnypilot is open source software. The user is free to disable data collection if they wish to do so.

sunnypilot logs the road-facing camera, CAN, GPS, IMU, magnetometer, thermal sensors, crashes, and operating system logs.
The driver-facing camera and microphone are only logged if you explicitly opt-in in settings.

By using this software, you understand that use of this software or its related services will generate certain types of user data, which may be logged and stored at the sole discretion of comma. By accepting this agreement, you grant an irrevocable, perpetual, worldwide right to comma for the use of this data.

## Licensing

sunnypilot is released under the [MIT License](LICENSE). This repository includes original work as well as significant portions of code derived from [openpilot by comma.ai](https://github.com/commaai/openpilot), which is also released under the MIT license with additional disclaimers.

The original openpilot license notice, including comma.ai’s indemnification and alpha software disclaimer, is reproduced below as required:

> openpilot is released under the MIT license. Some parts of the software are released under other licenses as specified.
>
> Any user of this software shall indemnify and hold harmless Comma.ai, Inc. and its directors, officers, employees, agents, stockholders, affiliates, subcontractors and customers from and against all allegations, claims, actions, suits, demands, damages, liabilities, obligations, losses, settlements, judgments, costs and expenses (including without limitation attorneys’ fees and costs) which arise out of, relate to or result from any use of this software by user.
>
> **THIS IS ALPHA QUALITY SOFTWARE FOR RESEARCH PURPOSES ONLY. THIS IS NOT A PRODUCT.
> YOU ARE RESPONSIBLE FOR COMPLYING WITH LOCAL LAWS AND REGULATIONS.
> NO WARRANTY EXPRESSED OR IMPLIED.**

For full license terms, please see the [`LICENSE`](LICENSE) file.

## 💰 Support sunnypilot
If you find any of the features useful, consider becoming a [sponsor on GitHub](https://github.com/sponsors/sunnyhaibin) to support future feature development and improvements.


By becoming a sponsor, you will gain access to exclusive content, early access to new features, and the opportunity to directly influence the project's development.


<h3>GitHub Sponsor</h3>

<a href="https://github.com/sponsors/sunnyhaibin">
  <img src="https://user-images.githubusercontent.com/47793918/244135584-9800acbd-69fd-4b2b-bec9-e5fa2d85c817.png" alt="Become a Sponsor" width="300" style="max-width: 100%; height: auto;">
</a>
<br>

<h3>PayPal</h3>

<a href="https://paypal.me/sunnyhaibin0850" target="_blank">
<img src="https://www.paypalobjects.com/en_US/i/btn/btn_donateCC_LG.gif" alt="PayPal this" title="PayPal - The safer, easier way to pay online!" border="0" />
</a>
<br></br>

Your continuous love and support are greatly appreciated! Enjoy 🥰

<span>-</span> Jason, Founder of sunnypilot
