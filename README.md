# MSI Linux Control

A Linux control centre for **MSI laptops**, the things MSI's Dragon Center
does on Windows, on Linux, without Dragon Center:

* **Battery charge threshold** ("stop charging at 60/80/100%"), the single
  biggest thing you can do for a laptop battery's long-term health.
* **Performance modes**, MSI's *shift* modes: eco / comfort / sport / turbo.
* **Fan modes**: auto / silent / advanced, plus **Cooler Boost** (both fans
  pinned at 100%).
* **Custom fan curves**: 6 temperature thresholds × 7 speed levels per fan,
  edited by dragging points on a graph.
* **CPU frequency limit**: one slider limits every core's maximum at
  once, with four quick slots for the caps you actually use, and a readout
  that names a kernel-side Turbo Boost disable instead of letting a lowered
  hardware ceiling read as a cap the app set.
* **Intel undervolting**: the ThrottleStop voltage offsets (core, GPU,
  cache, uncore, analog I/O) through MSR `0x150`; volatile by design, gated
  behind a config switch, needs the BIOS unlocked (the page says how).
* **Display overdrive**, the panel toggle from Dragon Center, when this
  model's EC register has been proven.
* **Profiles**: save any of the above under a name, including a `factory`
  profile captured from the EC so you can always go back.
* **Graphics mode (MUX)**: run the panel off the Intel iGPU (hybrid) or the
  NVIDIA GPU alone (discrete). Off by default; read the warning first.
* **Device and key toggles**: the webcam (and its kill switch), the Fn/Windows
  key swap and super battery, when the firmware's `msi-ec` driver exposes
  them. A machine that lacks a toggle shows it dead, with the reason, rather
  than guessing.
* **Live monitoring**: CPU/GPU temperature and fan **RPM**, plus what
  the kernel knows for free: the CPU's current running speed, the 1-minute
  load average, the GPU's clock when the driver publishes one, and memory in
  use. The temperatures are the EC's own sensors (the driver's
  `realtime_temperature`), the same readings the firmware's fan curve steers
  by, so they can sit a few degrees under per-core tools such as coretemp.
  Those are world-readable interfaces, so they keep working with the
  daemon down. The CPU-busy percentage (and, on NVIDIA proprietary graphics,
  the GPU clock) has a catch: busy% needs two `/proc/stat` samples only the
  daemon's lifetime makes possible, and the NVIDIA clock lives in NVML,
  loaded by the unprivileged front-end (the daemon talks to the kernel and
  nothing else).

Not every laptop is the same, so the laptop-specific facts live in a **model
registry** under `models/`: one small JSON file per model, holding that
machine's EC addresses, the features its firmware has, and its built-in
profiles. Not sure whether yours is supported?

```bash
msi-control detect          # what laptop am I, and is there a model for it?
```

A laptop with no model file still **works**: everything the `msi-ec` driver
exposes by itself (temperatures, shift and fan modes, Cooler Boost, the charge
limit) keeps going, and only the parts that need per-model registers (fan
curves, RPM, the graphics switch) are switched off rather than guessed at. The
GUI says so and points you at `detect`. Adding your model is a documented,
maybe-an-hour job; see [`CONTRIBUTING.md`](CONTRIBUTING.md) §
"Adding your model".

Three pieces, deliberately separate:

```
msi-control-gui  ──┐
msi-control ─┼──► Unix socket ──► msi-controld (root) ──► /sys/.../msi-ec + BAT*
            ┘        JSON             ▲
                                 msi-ec kernel driver
                                 (out-of-tree, debug=1)
```

Only **`msi-controld`** runs as root, and only it writes to the hardware: the
EC, the cpufreq sysfs files and the MSR voltage mailbox. The GUI and the
CLI are unprivileged clients. Every value they send is validated, every hardware
write is read back, and with the daemon down the GUI degrades to read-only
rather than lying to you.

---

## Why an out-of-tree driver

The kernel **does** ship an `msi-ec` driver (`drivers/platform/x86/msi-ec.c`,
`CONFIG_MSI_EC=m`), and on this machine it is already built. It is not enough:

* it exposes **only** the battery charge thresholds;
* it has no shift modes, no fan modes, no Cooler Boost, no curves, no RPM;
* it does not know this EC firmware.

The vendored driver is [**teackot/msi-ec**](https://github.com/teackot/msi-ec)
**v0.13**, which explicitly lists this machine's firmware:

```
16V1EMS1.118 // GS66 Stealth 10SE
```

and, critically, ships a **debug interface** (`debug/ec_get`, `debug/ec_set`,
`debug/ec_dump`) that is the *only* route to the fan-curve and tachometer
registers on this kernel. This box has no `ec_sys` module and
`CONFIG_ACPI_EC_DEBUGFS is not set`, so without that debug interface there is
no raw EC access at all. It is enabled by loading the module with `debug=1`,
which `install.sh` sets in `/etc/modprobe.d/msi-ec.conf`.

It installs into `/lib/modules/$(uname -r)/updates/drivers/platform/x86`,
which **shadows** the in-tree driver. That is intended and reversible
(`uninstall.sh`).

> The driver lives in `third_party/msi-ec/`: vendored, not a submodule, so
> the DKMS build needs no network.

---

## The EC register map (worked example: GS66, firmware family 16V1EMS1)

Every register below is one **model's** (the GS66 Stealth 10SE's), and in the
program it lives in [`models/gs66-stealth-10se/model.json`](models/gs66-stealth-10se/model.json),
not in the code. The section is kept here because it is the detailed write-up
of the map and the reasoning behind it; a model for another laptop is the same
shape with different addresses (see [`models/README.md`](models/README.md)).

Cross-checked between three independent sources: the [isw](https://github.com/YoyPa/isw)
project's `16V1EMS1` section (which carries a real EC dump from a GS66-10SE,
issue #220), teackot's `CONF_G1_3` configuration, and the in-tree driver's
charge-threshold semantics. All three agree.

| What | Address | Values |
|---|---|---|
| Performance (shift) mode | `0xf2` | eco `0xc2` · comfort `0xc1` · sport `0xc0` · turbo `0xc4` |
| Fan mode | `0xf4` | auto `0x0d` · silent `0x1d` · advanced `0x8d` |
| Cooler Boost | `0x98` | bit 7 |
| Charge threshold | `0xef` | end = raw minus `0x80`; start = end minus 10 |
| CPU temperature | `0x68` | °C |
| CPU fan duty | `0x71` | % |
| GPU temperature | `0x80` | °C |
| GPU fan duty | `0x89` | % |
| CPU curve: temps | `0x6a`-`0x6f` | 6 thresholds, °C |
| CPU curve: speeds | `0x72`-`0x78` | 7 levels, % |
| GPU curve: temps | `0x82`-`0x87` | 6 thresholds, °C |
| GPU curve: speeds | `0x8a`-`0x90` | 7 levels, % |
| CPU tachometer | `0xcc` | 2 bytes big-endian **period**; `RPM = 478000 // period` |
| GPU tachometer | `0xca` | same |

Not every register exists on every firmware revision: `super_battery`,
`webcam_block` and `fn_key`/`win_key` are **unsupported** on this config and
read back as absent. The GUI disables those controls rather than pretending.

### The fan-curve semantics are a step function

The fan runs at `speeds[0]` until the temperature *passes* `temps[0]`, then at
`speeds[1]`, and so on. Seven speeds, six thresholds. The GUI draws exactly
this shape (a staircase, not a line) because drawing an interpolation would
show you a curve the EC never follows.

### The `RPM = 478000 // period` constant

The tachometer bytes are a **period count**, not a speed. isw derives the
constant empirically; it is reproduced verbatim here because a wrong constant
prints plausible-looking nonsense (off by a factor, but still a believable
four-digit number).

---

## Install

```bash
./install.sh          # re-execs itself through pkexec for the root bits
```

Prerequisites, all checked before anything is written:

* **Secure Boot disabled**: an out-of-tree module will not load otherwise;
* `kernel-devel` for the *running* kernel (`uname -r`);
* `gcc`, `make`;
* `dkms` (the installer will `dnf install` it if missing, and falls back to a
  direct `make` + `depmod` if DKMS really will not work);
* `python3-pyside6` for the GUI; **only** the GUI needs it.

> The GUI is written against **PySide6** (the Qt for Python official binding).
> PyQt6 and PySide6 are API-compatible for everything used here; the
> difference is the import name and the licence (LGPL vs GPL).

What it does: builds and installs the driver via DKMS, writes
`/etc/modprobe.d/msi-ec.conf` (`options msi-ec debug=1`) and a
`modules-load.d` entry, copies the daemon/CLI/GUI to `/usr/local`, writes a
default `/etc/msi-control/config.json` (only if none exists), enables the
`msi-controld` systemd service, and installs a resume hook so settings
survive suspend.

Upgrading from the old **GS66 Center** is handled in the same run: if a
`gs66-centerd` install is found, `install.sh` stops and disables its service,
removes its unit, binaries, desktop entry and sleep hook, and copies your
config and saved profiles into the new locations first, so two daemons can
never end up owning the same embedded controller.

`uninstall.sh` reverses all of it; `--purge` also removes your profiles and
config.

### Install from packages

Two release formats are built from the same tree; both carry the same
programs, the model registry, the systemd unit and the vendored driver
source.

**RPM** (Fedora and friends). `make release` builds them into `dist/`:

```bash
sudo dnf install dist/msi-control-1.0.0-1.*.noarch.rpm \
                 dist/msi-control-driver-dkms-1.0.0-1.*.noarch.rpm
# optional GUI:
sudo dnf install dist/msi-control-gui-1.0.0-1.*.noarch.rpm
```

They deliberately split into three, matching who needs what:

| Package | What it is | Needs |
|---|---|---|
| `msi-control` | daemon, CLI, model registry, systemd unit + resume hook, modprobe config, desktop entry | `python3` |
| `msi-control-driver-dkms` | the msi-ec driver source under `/usr/src/` + DKMS build hooks | `dkms`, `gcc`, `make` |
| `msi-control-gui` | the PySide6 GUI only | `python3-pyside6` |

The driver package builds the module at install time via DKMS (the same
contract `install.sh` implements by hand), which needs `kernel-devel` for
the *running* kernel; if the headers are not there yet, the install still
succeeds and DKMS builds on the next boot once they are. Secure Boot must
be off, exactly as for `install.sh`.

Install to `/usr`, not `/usr/local`, and the unit is
`/usr/lib/systemd/system/msi-controld.service`. **If the programs were
installed from a checkout with `install.sh` first, run `./uninstall.sh`
before the RPM**: the manually installed unit under `/etc/systemd/system`
would shadow the packaged one, and the two would look like one daemon
while being two.

**tar.gz**. Also in `dist/`, unpack anywhere and use `install.sh` as
above:

```bash
tar -xzf msi-control-1.0.0.tar.gz
cd msi-control-1.0.0 && ./install.sh
```

The version both formats carry is `VERSION` in `src/msi_control.py`, the
same string `msi-control --version` and the GUI title bar print; there is
no second place to keep in sync.

### Verify

```bash
msi-control status            # everything, from the daemon
msi-control detect            # is this laptop's model file present?
ls /sys/devices/platform/msi-ec/debug   # present ⇒ RPM + curves available
systemctl status msi-controld
```

When the daemon is up, the deeper check is the **hardware self-test**
(`msi-control selftest --yes`), which is `verify.sh` as one command: it walks
every performance and fan mode, blips Cooler Boost, round-trips the charge
limit and your fan curves, and reads everything back. It restores the machine
exactly as it found it, whatever happens on the way, and it writes nothing to
the re-apply journal, so a future boot never replays a value it was merely
probing. The GUI offers the same test from Settings with a confirmation
dialog, and `msi-control selftest --yes --pr` prints a paste-ready markdown
report, which is exactly what a model pull request should attach.

---

## Use

```bash
msi-control status                       # full state
msi-control detect                       # identify this laptop + its model file
msi-control monitor                      # live view
msi-control mode sport                   # eco|comfort|sport|turbo
msi-control fan advanced                 # auto|silent|advanced
msi-control boost on                     # Cooler Boost
msi-control battery 80                   # stop charging at 80%
msi-control curve                        # show both curves
msi-control curve cpu --temps 58,63,68,73,78,83 --speeds 0,50,60,65,70,80,85
msi-control profile list
msi-control profile save quiet-office
msi-control profile apply gaming
msi-control graphics                      # graphics mode (MUX): hybrid | discrete
msi-control graphics discrete --yes       # switch it (reboot to apply)
msi-control freq                          # all-core max frequency (GHz)
msi-control freq 3.5                      # cap every core at 3.5 GHz
msi-control undervolt                     # Intel voltage offsets (show)
msi-control undervolt set core=-80 cache=-60 --yes   # write them
msi-control undervolt reset               # back to 0, now, not at reboot
msi-control overdrive                     # panel overdrive (model-gated)
msi-control webcam on                     # the camera, and its kill switch
msi-control fn-key right                  # which key acts as Fn: left|right
msi-control win-key on                    # the Windows key
msi-control super-battery off             # firmware's own battery saver
msi-control reapply                      # push persisted state back into the EC
msi-control selftest                      # verify.sh as one command (add --yes to run)
msi-control selftest --yes --pr           # the same, printing a paste-ready PR report
```

…or run `msi-control-gui` (also in your application menu as **MSI Linux Control**). It has
six sections, reached from a sidebar: Dashboard, Performance, Power, Devices,
Profiles, Settings. The sidebar itself tucks
away (`Ctrl+B`, or the chevron at the top-left corner, Notion-style) when
you want the whole window for the readings, and it comes back the same way.
The sections follow what you decide, not which kernel interface a knob talks
to: everything "make it fast or quiet" (shift mode, Cooler Boost, fan mode,
both editable fan curves, plus the CPU frequency limit and undervolting as
advanced cards) is one Performance page, the charge limit and super battery
are Power, and the graphics switch, panel overdrive, camera and key sides
are Devices. The frequency and undervolt cards can be hidden from Settings
by anyone who does not use them. The window,
the menu entry and the tray all carry the same
mark (MSI's red shield with **Tux** on it, and nothing else): it is built to be
read at the 16-22 px a taskbar actually renders, where a tile and a model
number turn into a dark square with a smudge in it, and the tray's copy is
tinted by the hottest temperature and labelled with it, so you can read the
machine's heat without opening anything. Settings can switch that copy to a
flat white or flat black shield to match a light or a dark panel, or turn the
reading off altogether. The tray also carries a menu with the everyday
switches on it: show the window, jump straight to a performance mode, Cooler
Boost, one of the three charge limits, and the frequency card's four quick
slots under a CPU frequency limit submenu (plus a Full speed action), all
through the same validated
daemon writes as the window, so a laptop that is doing fine never has to be
opened to change one of them. The Devices section carries the graphics
switch, the panel overdrive toggle (when this laptop's model file has proven
its register), and the camera and key toggles.

If no model file matches your laptop, the window carries an amber banner saying
so, the curve editor on the Performance page goes read-only with a notice, and
the Settings section
shows the model and where to get one; the app degrades to what the firmware
really supports instead of offering controls it cannot honour.

### The GUI

The interface is a header, a sidebar, and one page at a time, not a strip of
tabs, so the window reads as one system at any size:

* **MSI's colours, and one meaning per colour.** The accent is the app's only
  "this is selected / this is your value" colour, and it is MSI red by
  default. Settings offers a handful of other presets (blue, purple, teal,
  orange, pink), each with one pair per theme, because the swatch that reads
  on near-black turns to mud on white; every preset's contrast is measured
  the way the themes' is, and the shield mark stays MSI red whatever you
  pick, because the mark is the brand rather than a setting. The
  green→amber→orange→red band is reserved for temperature, so a red bar always
  means *hot* and never *chosen*, which is why the battery tile, a percentage
  and not a temperature, wears the accent instead. The band thresholds are
  anchored to the firmware's own fan curve (cool below 65, where the fans
  start working; critical at 90, where the curve has already maxed out), so
  a working laptop is not a wall of amber. The offline banner and the
  offline pill share one red, because they describe one condition.
* **Light and dark themes from one token set each.** The theme follows your
  desktop's colour scheme; set `MSI_THEME=light` or `MSI_THEME=dark` to force
  one. Every colour in the app comes from that set, so a theme change cannot
  leave a hardcoded grey stranded on a white background, and the *contrast*
  between text and its background is asserted in the test suite (the amber
  "hot" colour used to put white text at 2.9:1, which looks fine in a mockup
  and is unreadable in daylight). The two sets are asserted to define the same
  token keys, so a theme cannot silently lose a border.
* **One type scale, in pixels.** `setPointSize` and `setPixelSize` were mixed,
  so "the big number" rendered at two different heights depending on the page;
  every size now comes from one rung (`TYPE_MICRO` … `TYPE_DISPLAY`), and the
  smoke test asserts the nine dashboard tiles agree.
* **One control height.** Every button, field, spin box and sidebar row is the
  same height, from a single token, because widgets used to carry their own
  minimum height, which left the battery page's `Apply` standing 10 px taller
  than the `60%` preset beside it. Only the cooler-boost button (the tab's one
  big switch) and the charge slider are deliberately different, and the smoke
  test measures all of it.
* **A connection pill that tells the truth.** It reads *connecting…* until the
  daemon has answered once, *daemon online* while it is up, and *daemon
  offline* when it is not, in which case a banner appears stating that every
  reading is read-only and how to start the daemon. The app degrades to
  read-only; it does not pretend. The firmware in use sits permanently at the
  right of the status bar, which is where it used to be printed as a message
  that the next poll overwrote.
* **Keyboard first.** `Ctrl+1…8` move between sections, `Ctrl+R` re-reads
  everything, `Ctrl+B` tucks the sidebar away or brings it back, `Ctrl+Q`
  quits. The fan-curve points can be placed and nudged
  entirely from the keyboard.
* **The tray icon is yours to ink.** It carries the hottest reading on the
  shield, tinted by the temperature band, and Settings can make it a flat white
  or flat black shield for a themed panel, or hide the number, leaving both
  temperatures in the tooltip. That preference is a property of this window, so
  it is stored in the app's own settings (`QSettings`), not in the daemon's
  config, and it applies the moment you change it rather than on the next poll.
* **Nothing is written until you say so.** The charge slider and the curve
  editor both hold a pending value with Apply/Revert, so a slow drag never
  reprograms the charger and a half-finished curve never reaches the EC.
* **One copy, quiet in the tray.** Starting the app when it is already
  running does not start a second copy: the running one is brought forward
  instead, because two copies would poll the same daemon twice, paint two
  tray icons and fight over the saved window state. Closing the window
  hides it to the tray (Quit really quits), and while it is hidden the app
  slows its hardware polling to a 10 s beat with one immediate re-read when
  the window comes back: a tray badge does not need second-fresh readings,
  and each poll is a full read-back across the EC and every CPU's voltage
  mailbox.
* **Start with the session if you want it.** Settings / Startup writes the
  standard XDG autostart entry, and "Start in the tray" makes the session
  begin with no window at all: the tray icon is the way in, and a machine
  without a system tray falls back to opening the window.
* **The fan curve is your setting, so it is drawn in the accent.** Where the
  machine is *now* is a separate marker in its temperature colour, labelled
  with the reading; the curve itself used to be tinted by the live
  temperature, so an unchanged curve changed colour from minute to minute.

Both themes are checked in under `tests/shots/` and `tests/shots/light/`.

### Built-in profiles

| Name | What it does |
|---|---|
| `silent` | eco + silent fans |
| `balanced` | comfort + auto fans (the everyday default) |
| `gaming` | sport + advanced fans + a custom curve |
| `battery` | eco + auto fans, **charge limit 60%** |
| `factory` | *captured from your EC on first run*: exactly what the laptop shipped with |

`factory` is written on first start by reading the EC's own curve, so it is
your guaranteed way back.

**Only `battery` sets a charge limit.** Applying `silent`, `balanced`,
`gaming` or `factory` leaves your charge limit exactly where it is. The limit
is a battery-health choice rather than a performance one, so a performance
profile has no business moving it; previously all three carried
`charge_end: 100` and applying one silently undid a limit you had deliberately
picked. The rule is uniform: **a profile that does not mention a charge limit
does not touch one.**

The same absent-means-untouched rule covers the two CPU-side keys a saved
profile may carry. `save-current` also snapshots the all-core frequency limit
you have set and any nonzero voltage offsets you have applied, as
`freq_khz` and `undervolt` (`{plane: millivolts}`, only the planes you named:
a profile cannot zero an offset it did not mention). Applying a profile that
carries them sets the cap and pushes the offsets; the built-ins mention
neither, so they never change your CPU settings. Offsets in a profile obey
the same gate as the Undervolting page: if `AllowUndervolt` is off the rest
of the profile applies and the offsets are skipped with a warning.

### Config: `/etc/msi-control/config.json`

The default is the repo's [`etc/config.json`](etc/config.json); `install.sh`
copies it in on first install and never overwrites an existing one.

```json
{
  "RestoreLast": true,        // re-apply last state at boot
  "DefaultProfile": null,     // apply this profile at boot instead (wins over RestoreLast)
  "AllowRaw": false,          // expose the raw EC peek/poke (`msi-control raw`)
  "AllowMuxSwitch": false,    // allow the graphics-mode (MUX) switch
  "AllowUndervolt": false,    // allow writing Intel voltage offsets
  "SocketGroup": "wheel",     // who may talk to the daemon
  "ReapplyOnResume": true     // re-apply after suspend
}
```

`AllowRaw` is **off** by default on purpose: one wrong EC byte can crash the
embedded controller and take the machine with it. Everything the GUI and CLI
normally do goes through validated paths that read back after every write.

`AllowMuxSwitch` is **off** for a different reason; see below.

### Graphics mode: the MUX switch

A laptop with two GPUs has to pick which one drives the built-in panel:

| Mode | What it is | Who wants it |
|---|---|---|
| **Hybrid** | The Intel iGPU drives the panel; the NVIDIA GPU renders on demand and hands frames over (Optimus) | most of the time; the dGPU can power down, so the machine runs cooler and the battery lasts longer |
| **Discrete** | The NVIDIA GPU drives the panel directly; the iGPU is switched off | maximum frame rate, no compositing hop, every frame through the dGPU |

```bash
msi-control graphics                 # show it
msi-control graphics hybrid  --yes   # request it; takes effect at next boot
msi-control graphics revert          # undo the last switch
```

It needs `"AllowMuxSwitch": true` in the config **and** `--yes` on the command
line (the GUI asks with a dialog instead). A switch requires a **reboot** to
take effect, and this program will never reboot your machine for you.

#### ⚠️ Read this before you switch

* **The switch writes bytes outside the documented EC map**: the UEFI variable
  `MsiDCVarData` (`dd96baaf-145e-4f56-b1cf-193256298e99`) and, depending on
  which protocol the firmware speaks (see below), data byte 5 of that variable
  plus the trigger byte at `0xd1`, or byte 1 plus `0xd1` plus register `0x2e`
  bit 6 (MSI's "PXCT" bit). These are the only addresses this program writes
  outside its documented setting map, and `msi-ec` itself has **no MUX support
  at all**, so none of it is vendor-documented for Linux.
* **The mechanism is reverse-engineered.** It is cross-checked against
  [`ElXreno/msi-gpu-switcher`](https://github.com/ElXreno/msi-gpu-switcher),
  which drives the same protocols, but that tool was developed and tested on
  an **AMD** MSI Alpha 17 C7VG, not on this model.
* **MSI's own MUX documentation does not list a 10th-generation MSI.**
  ArchWiki's *MSI GS66 11UX* page records reverse-engineering this switch
  **failing** for that machine. A wrong value can leave you with **no display
  at all**.
* **If the panel does not come up after a reboot, recovery means the
  firmware**: clear CMOS / reset the BIOS to defaults, which restores the
  hybrid setting. This program cannot help you from a machine with no screen.

Given all of that it is deliberately awkward to reach, it backs the current
value up to `/var/lib/msi-control/mux-backup.json` (the raw efivarfs image,
byte for byte) before it writes anything, `msi-control graphics revert`
puts that back, and it is **never** applied automatically: not at boot, not
on resume, not from a profile. A graphics switch is a decision, not a setting.

#### How it knows what mode you are in

The request lives in the UEFI variable `MsiDCVarData`, and its firmware
comes in two dialects, told apart by a marker bit:

* **Three-mode firmware** (newer Optimus machines): data **byte 5** holds
  the request in bits 0-1 (`0` hybrid, `1` discrete, `2` integrated), what
  was applied at boot in bits 2-3, and marker bit 4 (`0x10`). Bit 5 says
  whether integrated mode exists at all; bit 6 set means discrete is **not**
  supported, and the GUI then refuses the switch rather than writing a
  request the firmware will ignore. A switch is byte 5, the trigger and the
  acknowledge, exactly what MSI Center sends.
* **Legacy firmware** (the Alpha 17 the above tool was written for):
  variable byte 1, the trigger, and the state bit `0x2e` bit 6.
* **Everything else**: the variable carries no documented request, and this
  program says so instead of guessing. On this project's own GS66
  (`16V1EMS1`) byte 1 is written by the firmware itself at every POST and
  holds the applied mode, not a request; reading it as one used to produce a
  permanent phantom "next boot: Discrete, reboot required" on a machine that
  booted hybrid every time. That is fixed: a request is only believed when
  the three-mode marker bit is present (found 2026-11-15, by watching the
  variable get rewritten one second after every boot).

Three independent sources, when the firmware documents all of them:

| Source | Read from | Says |
|---|---|---|
| EC state bit | register `0x2e` bit 6, via the daemon | what the EC currently holds (firmware that has the document) |
| UEFI variable | `MsiDCVarData` byte 5, marker-gated (world-readable) | what the firmware will do at the **next POST** |
| PCI bus | is there an Intel `0x8086` display controller? | what the machine is **actually running right now** |

The third one is the honest one: the firmware powers the iGPU down in discrete
mode, so its absence is an observation rather than a claim. The panel shows
both, `running now` (PCI) and `at next boot` (UEFI variable), so a switch
you have requested but not yet rebooted into is visible as exactly that,
instead of the UI pretending the change already happened.

Reading all three needs no root (the variable and the PCI bus are
world-readable), so `msi-control status` still reports the mode with the
daemon down. Only the EC register needs the daemon, and the offline view says
so rather than guessing.

### CPU frequency: one limit for every core

`msi-control freq` limits the *maximum* frequency of every core at once by
writing one `scaling_max_freq` per cpufreq policy (the same thing four
setfreq scripts on a desktop do, in one knob):

```bash
msi-control freq          # show every core's cap + the hardware range
msi-control freq 3.5      # limit all cores to 3.5 GHz (values reset at reboot)
```

The value is clamped to what the CPU reports (`cpuinfo_min_freq`…
`cpuinfo_max_freq`), and where the requested max is below a core's current
*minimum*, the floor is lifted with it so the pair can never be inverted.
It is a sysfs knob, not an EC byte, and it limits rather than forces:
nothing pins the CPU at the cap, it merely cannot exceed it. The kernel
resets it at every boot, so it is deliberately not part of the re-apply
snapshot. The GUI page holds the slider pending until you press Apply and
carries four quick slots (store the values you actually use). Clicking a
stored slot applies it immediately, with no second button: the slot is a
one-click cap the way a desktop script was, and it goes through the same
validated write as Apply.

### Undervolting an Intel CPU

Undervolting lowers the voltage the CPU runs at, which lowers heat and
fan noise at the same performance. On Linux the interface is MSR `0x150`,
Intel's own OC mailbox: the same protocol ThrottleStop drives on Windows.
It works on 6th-10th generation Intel CPUs (this project's own i7-10875H
is a 10th generation Comet Lake).

**Your BIOS ships with it locked, and it can only be unlocked in the BIOS.**
After the Plundervolt disclosure (CVE-2019-11157) the microcode ignores
these writes. On MSI machines the route is the Advanced OC menu: disable
**Overclocking Lock**, **CFG Lock** and **Undervolt Protection**. There is
no way to read the lock from the OS; a write that does not read back is
the only signal, and the daemon reports exactly that, with the BIOS route,
rather than claiming a success it cannot see.

Safety properties, all deliberate:

* **Offsets are volatile.** They clear at every reboot *and* at suspend.
  If an offset is too deep and the machine freezes, a reboot recovers it:
  nothing persistent ever holds a voltage the machine has not survived.
  For the same reason a deep offset never survives a suspend you can also
  use as recovery.
* **The range is clamped** to `0 … -300 mV`, five voltage planes (core,
  GPU, cache, uncore, analog I/O). The reference tools start warning
  around -200.
* **Writing needs the config gate** (`"AllowUndervolt": true`) *and*
  `--yes` on the CLI, or a confirmation dialog in the GUI.
* **The app re-applies a saved set when the app starts, not at boot.**
  If you want your offsets back, save them on the Undervolting page (the
  *Use at startup* button); the GUI re-applies that set when *it* starts,
  because a set the machine has not survived would otherwise stick around
  invisibly. If the machine freezes after an apply, do not press the
  startup save button until you have found stable values.

```bash
msi-control undervolt                                # read the five planes
msi-control undervolt set core=-80 cache=-60 --yes   # apply (volatile!)
msi-control undervolt reset                          # all back to 0, now
```

Test the way testers do: go deeper in small steps, one plane at a time,
load the CPU (a compile, a stress test) for some minutes between steps,
and treat a freeze as a signal to back off 20 mV, not as a failure.

### Display overdrive

The panel overdrive toggle from Dragon Center is one EC bit, addressed per
model: a model file that has proven its register carries
`features.display_overdrive` plus `ec.overdrive` (address, bit). On the
models it was measured on (same generation GP76) it is bit 4 of the same
byte that holds the webcam and the MUX state, so it is written as a one-bit
read-modify-write, never a whole-byte poke. The control is on the
Performance page, next to the graphics switch, and it refuses (rather than
guesses) on models without a proven register.

---

## Safety model

1. **Validation.** Every client value passes `msi_control.check_*` on the
   *daemon* side; the GUI and CLI validate too, but the daemon never trusts
   them. Curves must be 6 strictly-increasing temperatures and 7
   non-decreasing speeds, all in range; charge limits are 20-100.
2. **Read-back.** Every hardware write is followed by a read: an EC byte, a
   cpufreq sysfs value, an OC mailbox plane. Hardware that silently ignores
   a write is indistinguishable from hardware that accepted it, so the
   daemon refuses to report success unless the value really stuck. Undervolt
   read-back is also the *lock detector*: a locked BIOS is indistinguishable
   from a refused write, so that is how it is reported.
3. **Serialisation.** All EC access, reads included, takes one lock: the
   driver's debug interface is write-address-then-read-value on one file, so
   two unlocked transfers can each receive the other's byte, and the kernel's
   ACPI code talks to the same controller besides.
4. **Least privilege.** Only `msi-controld` is root. The socket is `0660
   root:wheel`, and `wheel` already implies admin, so socket access grants
   nothing new. **Nothing over HTTP can reach the EC**: there is no web
   surface at all.
5. **No subprocesses in the daemon.** It reads and writes files at fixed
   sysfs paths, nothing else.

---

## Layout

```
src/msi_control.py     model registry, EC map, validation, protocol  (shared)
src/msi_controld.py           the privileged daemon
src/msi-control        CLI (status · detect · monitor · mode · fan · boost ·
                       battery · curve · profile · graphics · freq ·
                       undervolt · overdrive · reapply · raw · wait)
src/msi-control-gui           PySide6 GUI
models/<id>/model.json one laptop model: the per-model EC map + features
models/README.md       the model-file format, field by field
tests/test_msi_control.py     235 offline tests: fake sysfs + RAM-backed EC
tests/gui_smoke.py     headless GUI construction + behaviour + screenshots
tests/shots/           committed screenshots: dark, and light/ beside it
tools/                 hardware probes (need root) + fixup/recapture helpers
third_party/msi-ec/    the vendored teackot driver v0.13
systemd/               service unit + resume hook
modprobe/              msi-ec.conf (debug=1)
desktop/ icons/        menu entry + SVG icon
etc/config.json        the default config template install.sh installs
packaging/rpm/msi-control.spec  the rpm build (make rpm; @VERSION@ substituted)
install.sh uninstall.sh verify.sh
Makefile               make check / test / smoke / verify / release / rpm …
README.md CONTRIBUTING.md AGENTS.md CHANGELOG.md TODO.md APP_DETAILS.md
LICENSE                GPL-2.0-or-later (the whole program)
```

### Tests

```bash
python3 tests/test_msi_control.py                     # 235 tests, no root, no hardware
QT_QPA_PLATFORM=offscreen python3 tests/gui_smoke.py   # needs PySide6

make check                                     # both of the above + a syntax check
make shots                                     # regenerate tests/shots/
make shots-light                               # regenerate tests/shots/light/
make release                                   # dist/ tar.gz + rpm + src.rpm
```

The GUI smoke test renders one PNG per section into `tests/shots/` and then
asserts behaviour a screenshot cannot show: WCAG contrast ratios, the battery
tab's pending-vs-applied state machine, keyboard access to the curve editor,
the wording of every confirmation, the dashboard's numbers against their
labels, the battery chip's colour policy, and the graphics-card states. It
also checks the things two eyeballs cannot: that the light and dark token sets
define **the same keys**, that the accent and its ink clear 4.5:1, that the
sidebar and the page stack are the same list, that every nav glyph draws
something, that **every button, field and sidebar row is the same height**
(one 10 px-taller button is invisible as a bug; it just looks emphasised),
and that the icon it ships and the mark it paints are the same silhouette,
with nothing behind the shield. `make shots` and `make shots-light` regenerate
the two checked-in sets.

The suite builds a **fake sysfs tree** (cpufreq policies included) and a
**RAM-backed EC**, plus a fake OC mailbox standing in for `/dev/cpu/*/msr`,
then runs the real daemon in-process and drives it over the real socket, so
protocol, validation, profiles, restore-after-reboot and the CLI are all
exercised end-to-end. The environment variables `MSI_SYSFS`, `MSI_SOCK`,
`MSI_CONFIG`, `MSI_STATE`, `MSI_CPU_DEV`, `MSI_MEMINFO` (a fake
`/proc/meminfo`), `MSI_STAT` and `MSI_LOADAVG` (fake `/proc/stat` and
`/proc/loadavg`) redirect every path, and `MSI_NO_NVML` pins the NVIDIA
probe off so the suite is deterministic on a machine that has the library,
which is what makes this possible without root.

It deliberately covers the ugly cases: an EC byte that refuses to be written
(read-back must catch it), a `True` that must not become fan speed 1, a
hostile profile name trying to escape its directory, the daemon socket being
cleaned up on SIGTERM, and the CLI still answering (in degraded mode) when the
daemon is down.

The graphics-mode tests are as much about what the switch **refuses** to do as
about the bytes it writes: it must not write while `AllowMuxSwitch` is off,
must not write without saving a backup, must not touch the neighbouring bits
of `0x2e` (bit 1 is the webcam), must not report a switch it did not read
back, and must not leave the UEFI variable mutable if the write fails.

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `msi-control status` says the daemon is down | `systemctl status msi-controld`; check `journalctl -u msi-controld` |
| The window shows an amber "no model" banner | this laptop has no model file yet. Run `msi-control detect`; fan curves, RPM and the graphics switch are off until you add one (see `CONTRIBUTING.md`) |
| `msi-control detect` reports `matched: NOTHING` | as above: temperatures, shift/fan modes, Cooler Boost and the charge limit still work; a draft is `msi-control detect --write DIR` |
| Status shows no RPM, no curves | the driver's `debug` interface is off; check `cat /sys/module/msi_ec/parameters/debug`; it needs `debug=1` **at load time** (`modprobe -r msi-ec && modprobe msi-ec`) |
| `permission denied` on the socket | you are not in `wheel` (or `SocketGroup` was changed) |
| Driver not present at all | `modprobe msi-ec`; if that fails, `dmesg \| tail -20`: most likely Secure Boot, or headers for a *different* kernel than the one running |
| DKMS build failed | `dkms build msi-ec/0.13 -k $(uname -r)` for the real error; the installer falls back to a direct build automatically |
| Settings reset after suspend | expected if the firmware resets the EC; the resume hook re-applies them; check `ReapplyOnResume` is still `true` |
| GUI does not start | `python3 -c 'import PySide6'`; install `python3-pyside6`. The CLI works regardless |
| The graphics switch is greyed out | it is off by default; set `"AllowMuxSwitch": true` in the config and restart `msi-controld` |
| Switched the graphics mode but nothing changed | that is by design: it applies at the **next reboot**. The card says `reboot required` until it does |
| No display after a graphics switch | reset the firmware (clear CMOS / BIOS defaults) from an external screen, then `msi-control graphics revert` |
| The undervolt apply reports a refusal | the BIOS lock; the message lists it: Advanced OC menu, Overclocking Lock / CFG Lock / Undervolt Protection off, then try again |
| Undervolt offsets silently vanished | they clear at reboot and suspend by design; open the GUI (it re-applies your startup set) or re-run the `set` command |
| `msi-control freq` says cpufreq is unavailable | no `/sys/devices/system/cpu/cpufreq`; an exotic BIOS or a CPU without scaling. Nothing is guessed |
| The overdrive control is greyed out | this model file has no proven register for it; see `models/README.md` |
| `msi-control selftest` prints a refusal | by design: it writes real modes to your EC. Read the message and re-run with `--yes` |
| The self-test reports a failed check | copy the report (`selftest --yes --pr` or the Settings button) into an issue; the failing line names the register or file that ignored us |

---

## License

**GPL-2.0-or-later**. The full text is [`LICENSE`](LICENSE) at the root of
the tree.

* The daemon, CLI, GUI and the model registry are released under
  GPL-2.0-or-later; no copyright headers are carried because the LICENSE
  file is the single statement of it.
* The vendored driver, `third_party/msi-ec/`, is
  [teackot/msi-ec](https://github.com/teackot/msi-ec) **v0.13** upstream,
  GPL-2.0-or-later in its own right, kept in-tree (not a submodule) so the
  DKMS build needs no network. It keeps its own `LICENSE`, its own
  headers, and its own file names; nothing inside it is renamed or
  re-licensed. Their
  [upstream project](https://github.com/teackot/msi-ec) is where the
  driver-level bugs belong (a register not exposed, a wrong attribute);
  this project's bugs (the daemon, the GUI, a wrong model file) belong
  here.
* Contributions you open here are accepted under GPL-2.0-or-later by the
  act of opening them; see [`CONTRIBUTING.md`](CONTRIBUTING.md), and note
  that register maps copied from other projects must be licence-compatible
  and credited in the model's `provenance` field.
