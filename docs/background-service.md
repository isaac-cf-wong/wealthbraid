---
title: Run in the background
description: Keep the web UI running with systemd or launchd.
---

`wealthbraid serve` runs in the foreground and stops when its terminal closes.
To keep the web UI available, let your operating system's service manager run
it. The service manager starts it when you log in, restarts it after a crash,
and collects its output.

The examples assume that wealthbraid was installed with
`uv tool install wealthbraid`, that the book is in `finances` in your home
directory, and that port 8765 is free. Change them to match your setup.
`command -v wealthbraid` prints where the program is installed.

**The web UI has no login.** Anyone who can open the page can approve operations
as you. It only listens on the loopback interface, so other machines can't reach
it, but **other accounts on the same machine can**, for as long as it runs.
Don't keep it running on a machine you share with people you don't trust.

## Linux (systemd)

Create `~/.config/systemd/user/wealthbraid.service`. systemd replaces `%h` with
your home directory:

```ini
[Unit]
Description=wealthbraid web UI

[Service]
ExecStart=%h/.local/bin/wealthbraid --book %h/finances serve --port 8765
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

Run it as your own user, not as root:

```bash
systemctl --user daemon-reload
systemctl --user enable --now wealthbraid   # start now and at every login
systemctl --user status wealthbraid         # is it running?
journalctl --user -u wealthbraid -n 50      # recent output
```

A user service normally stops when you log out. To start it at boot and keep it
running without a login session, run `loginctl enable-linger` once.

To remove it:

```bash
systemctl --user disable --now wealthbraid
rm ~/.config/systemd/user/wealthbraid.service
systemctl --user daemon-reload
```

## macOS (launchd)

Create `~/Library/LaunchAgents/wealthbraid.plist`. launchd doesn't expand `~`,
so replace `/Users/you` with your home directory everywhere:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>wealthbraid</string>
    <key>ProgramArguments</key>
    <array>
        <string>/Users/you/.local/bin/wealthbraid</string>
        <string>--book</string>
        <string>/Users/you/finances</string>
        <string>serve</string>
        <string>--port</string>
        <string>8765</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <dict>
        <key>SuccessfulExit</key>
        <false/>
    </dict>
    <key>StandardErrorPath</key>
    <string>/Users/you/Library/Logs/wealthbraid.log</string>
</dict>
</plist>
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/wealthbraid.plist   # start now and at every login
launchctl print gui/$(id -u)/wealthbraid                                    # is it running?
tail -n 50 ~/Library/Logs/wealthbraid.log                                   # recent output
```

To remove it:

```bash
launchctl bootout gui/$(id -u)/wealthbraid
rm ~/Library/LaunchAgents/wealthbraid.plist
```

## After an upgrade

The running service keeps using the old version until you restart it:

```bash
uv tool upgrade wealthbraid
systemctl --user restart wealthbraid                  # Linux
launchctl kickstart -k gui/$(id -u)/wealthbraid       # macOS
```

New records don't need a restart. The web UI reads the book again for every
page, so changes made from the command line show up when you reload.

## More than one book

Each server shows one book. For a second book, add another service with its own
name (and its own `Label` on macOS), book path, and port.

## From another machine

The server refuses any address other than loopback. Use an SSH tunnel, with the
**same port at both ends**, because the server rejects requests that name a
different port:

```bash
ssh -N -L 8765:127.0.0.1:8765 you@your-server
```

Then open `http://127.0.0.1:8765` on the machine where you ran `ssh`. If that
port is taken there, change the port of the service as well as both ports in the
tunnel. A reverse proxy that forwards its own host name won't work, and one that
rewrites it would publish an interface with no login.
