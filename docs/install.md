# Install on the Orange Pi

You need an Orange Pi 5 running PhotonVision v2026.3.4, and a laptop. The login is `photon`, password
`vision`. If `photonvision.local` doesn't work, use the Orange Pi's IP address.

## Install

1. Put the Orange Pi on a network with internet, by cable to a router. If PhotonVision has a static
   IP, switch it to DHCP first (Settings > Networking) and back afterwards.
2. On the laptop, in the project folder (PowerShell works):

   ```
   ssh photon@photonvision.local "rm -rf field-radar; mkdir field-radar"
   scp -r field_radar deploy pyproject.toml uv.lock config.example.toml photon@photonvision.local:field-radar/
   ssh photon@photonvision.local
   ```

3. On the Orange Pi:

   ```
   cd field-radar
   sudo bash deploy/install.sh
   sudo nano /opt/field-radar/config.toml
   sudo systemctl restart field-radar
   ```

4. Open `http://photonvision.local:5802`. The dashboard lists anything that still needs fixing.

It now starts whenever the robot is switched on. To see the log, run
`sudo journalctl -u field-radar -f`.

## Update

Repeat step 2, then run `sudo bash deploy/install.sh` again. Your settings are kept. This needs
internet only if the packages changed.

`photonlibpy` in `pyproject.toml` must match your PhotonVision version. If you change it, run
`uv lock` on the laptop before copying.

## A new event

**Delete the last event's schedule.** Match numbers repeat, so it would give the wrong teams.

```
sudo rm -f /opt/field-radar/data/schedule.json
sudo systemctl restart field-radar
```

Then type the six teams into the dashboard before each match. No internet is needed.

Or load the whole schedule once it is published. You need a laptop with internet, such as a phone
hotspot, and a key from thebluealliance.com/account. At home, install
[uv](https://docs.astral.sh/uv/) and run the first two lines once: they fetch your settings and
several hundred MB of packages.

```
scp photon@photonvision.local:/opt/field-radar/config.toml .
uv sync --no-dev
uv run --no-dev python -m field_radar schedule 2027casj --key YOUR_KEY
scp data/schedule.json photon@photonvision.local:
ssh -t photon@photonvision.local "sudo cp schedule.json /opt/field-radar/data/ && sudo systemctl restart field-radar"
```

Load it again after alliance selection to get the playoff matches.

## Uninstall

This deletes your settings too. PhotonVision is not affected.

```
sudo systemctl disable --now field-radar
sudo rm -rf /opt/field-radar /etc/systemd/system/field-radar.service
sudo systemctl daemon-reload
sudo userdel field-radar
```
