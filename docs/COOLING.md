# Cooling and fan control

> **Experimental.** Reading temperatures is safe. Fan control has been tested on a few machines only (Linux more than Windows); keep an eye on the temperatures when you try it. It stays off until you turn it on, and nothing moves until you choose a profile for a channel.

**Status: phase 0 (read-only) 0.49.52; phase 1 (control, opt-in) 0.49.53; phases 2 and 3 (calibrated mode, GPU fans, anticipation, cooling-only hosts, BMC reading) 0.49.54.** DLLM reads the temperatures, fans and cooling controllers of every computer and judges each component by **its own**
limits. Fan control (phase 1, Linux) is **optional and per channel**: nothing is touched until you choose a profile for a channel. The calibrated mode learns each fan by measuring (see below).

Turn the section on in *System → Cooling (experimental)*; a **Cooling** tab appears with every computer of the cluster (the orchestrator's own and each node).

![System → Cooling (experimental): the switch that adds the Cooling tab](img/cooling-switch.png)

![Cooling tab on the real lab: a container that sees its host's sensors (a CPU, an NVMe drive, a board chip, a GPU with its fan), an NVIDIA card and an AMD card inside virtual machines, and a node whose DLLM is older than this feature (network addresses hidden)](img/cooling-tab.png)

Each component shows **its own** limit in brackets (the second number is where it throttles or shuts down), where that limit comes from (declared by the chip, by the driver, by the disk, the maker's published maximum for that CPU, or *assumed*)
and the margin that remains.

## Names and identifying each fan

Header names such as `hwmon4/pwm2` say little. Every sensor, fan and control channel has a ✏️ to give it **a name of your own** («Front intake», «CPU cooler»); it is shown in bold with the
original name in brackets, and kept in the cluster options per computer.

To find out which header is which, press **Identify** on a channel (or **Identify one by one** for all of them): the channel goes to full speed for 20 seconds, DLLM tells you which
fan(s) sped up and asks for a name, and gives the channel back to what it was before moving to the next. If the computer reports no fan speed (no tachometer), you hear which one spins up.

Moving a fan needs a one-time permission on that computer: `dllm fan setup` installs a small root helper (`/usr/local/libexec/dllm-fan`) with a `sudo`
rule limited to that script (`dllm fan status` / `dllm fan remove`). The helper only accepts a `pwmN` file of a `hwmon` chip, saves the mode and value the channel had before the first
boost, and a detached timer gives them back after the time asked even if DLLM dies. Another controller running (CoolerControl, `fancontrol`…) may overwrite the value while you test: the fan
still shows the rise in rpm.

## Controlling a fan (phase 1)

In the **Control** column of a channel pick a profile (once, per computer, `dllm fan setup` must have been run so DLLM may move fans):

- **Quiet, Balanced, Performance:** a curve of speed against how far the hottest chosen component is from **its own target** (not an absolute temperature), so the same preset suits a CPU that throttles at 82 °C and a GPU that does at 95 °C. Choose what it follows: everything, or only CPU, GPU, disks or memory.
- **Fixed:** a constant speed (the floor and the safety ceiling still apply).
- **Pump:** tick it for an AIO or custom-loop pump: it never goes under 40 % and never stops.
- **Back to automatic** gives the channel back to the firmware.

What keeps it safe:

| Rule | Behaviour |
|---|---|
| Hard ceiling | any primary sensor within 4 °C of its limit, or hot/critical, forces 100 % whatever the curve or the chosen sources say |
| Floor | a fan never goes under 20 % unless you allow it to stop; a pump never under 40 % |
| No hunting | speed goes up at once, comes down 4 points per reading and only after the temperature fell 2 °C below the one that raised it |
| Stall | at ≥30 % and 0 rpm for 4 readings: the channel is given back to the firmware and an alert is shown |
| No sensor | if nothing readable matches, the channel is given back to the firmware |
| Another controller | CoolerControl, `fancontrol`… running: DLLM refuses unless you confirm it may take the channel |
| Dead man | every order lives 15 s and is renewed every 3 s; if DLLM dies or freezes, the helper's watcher gives the original mode and value back |
| Not on the network | the loop runs on the computer that owns the fans and the profiles are stored there; losing the orchestrator changes nothing |

The channel's own RPM (the `fanN` with the same number as `pwmN`) is used for stall detection when the chip reports it; a channel without tachometer is controlled by temperature alone.

## Principles

1. **Discover, never assume.** Nothing is written for a particular board or card. DLLM looks at what the kernel and the drivers publish, and when something is not
   there it says so instead of guessing; what it cannot know it learns by measuring (the calibrated mode).
2. **Each component is judged by its own limit** (the maximum its maker or its driver declares), not by a number of ours.
3. **Native.** Only the kernel interfaces (`hwmon`, thermal zones) and, if present, the vendor tools of the machine (`nvidia-smi`, `smartctl`). DLLM stays standard-library only.
4. **Never fight another controller.** If CoolerControl, `fancontrol`, `thermald`… is running, DLLM says so and will not take a channel without being told to.
5. **Optional and reversible.** Off by default; every change can be undone and falls back to the firmware's automatic mode.

## What is read, and where the limits come from

For every temperature the limit is taken from the first source that has one:

| Order | Source | Gives |
|---|---|---|
| 1 | `hwmon` files `temp*_max`, `temp*_crit`, `temp*_emergency` (CPUs, NVMe drives, AMD and Nouveau GPUs, memory modules, many boards) | maximum recommended, critical, shutdown |
| 2 | `nvidia-smi -q -d TEMPERATURE` | max operating, slowdown and shutdown temperature of each NVIDIA card |
| 3 | The kernel thermal zone the chip reports (`trip_point_*`: passive, hot, critical) | throttling and critical point of boards (ARM, single-board computers, laptops) whose chip publishes none; also zones with no `hwmon` chip |
| 4 | `smartctl` (read-only, `-n standby`: it never wakes a sleeping disk), only for SATA drives the kernel has no sensor for | the operating limit the disk declares |
| 5 | For CPUs whose driver declares none (AMD's `k10temp` publishes no threshold), a small table of the maximum operating temperature **published by the maker for that model** (Ryzen 1000 to 9000; extend it with a pull request), shown as «published maximum of this model» | the model's own maximum |
| 6 | A conservative default by class (CPU 85 °C, GPU 90 °C, memory 85 °C, SSD 65 °C, hard disk 55 °C, other 70 °C), **marked «assumed»** | only when nothing above exists |

Absurd values are ignored: some NVMe controllers publish 65 261 °C for «no limit», and a firmware table can declare a critical point at 20 °C (a running component never has a limit under 40 °C). A sensor that reads exactly 0 °C has nothing connected, and the auxiliary inputs of a motherboard chip (`AUXTINx`, `PCH_*`), mostly wired to nothing, are listed but never raise an alarm. A sensor with no label of its own is classified by what it says it measures
(a chip DLLM has never seen with a `GPU Core` label is still treated as a GPU).

The **target** is the temperature a curve should aim at: the limit minus a margin of 7 °C for CPUs, 8 °C for GPUs, memory and storage, 10 °C for the rest.
Real examples read on the lab: a CPU that declares `max 82 / crit 100` gets a target of 75 °C; an NVMe drive with `80.85 / 84.85` gets 72.8 °C; a GPU with `95 / 105 / 135`
(emergency) gets 87 °C and a hard limit of 135 °C.

Besides temperatures it lists the **fans** (RPM or percentage), the **control channels** (`pwmN`, with the mode: full speed, manual, or automatic by the chip or the firmware;
how it is driven: with an enable switch or always manual, DC or PWM, its range when it is not 0-255, whether the chip has its own curve or an RPM target) and the
**controllers** already running. A summary counts how many sensors are within target, above it, over their limit or at shutdown level.

## Fan types: PWM (4 pins), voltage (3 pins) and fans with no tachometer

A board header can drive a fan in two ways and DLLM treats them as different things:

- **PWM (4-pin fans):** the speed is a duty cycle on a control wire. The chip exposes `pwmN` and often `pwmN_mode = 1`.
- **DC voltage (3-pin fans, and some 4-pin ones set that way):** the speed is the supply voltage (`pwmN_mode = 0`). It is read the same way, but such a fan needs a **higher minimum to start**
  (it can stall at 30-40 %), so the calibrated mode measures where it starts and where it stalls instead of assuming a floor, and uses a short **start kick** (a moment at full speed) when it needs one.
- A 3-pin fan on a header forced to **PWM** simply runs at full speed (it has no control wire): the calibration sweep sees that the speed never changes and says so; if the chip lets
  software switch the header to DC (`pwmN_mode` writable, shown as «DC/PWM selectable») it can offer to try it, asking first and restoring the original mode afterwards. When the
  header is electrically PWM-only the fan simply cannot be regulated, and DLLM reports it.
- **No tachometer (2-pin fans, or a header without the sense wire):** there is no RPM feedback, so there is no stall detection. Such a channel is controlled from temperature alone, with a
  conservative floor and a warning.

The panel already shows, per channel, whether it is driven by DC voltage or PWM, whether the signal is selectable and whether it has a tachometer.

## What it cannot do from where it runs

- **In a container or a virtual machine the chassis fans belong to the physical host.** DLLM says so and only offers control where the channels are real and writable.
  Inside a virtual machine that owns a passed-through GPU the card's own fan is visible and could be controlled.
- **Windows** has no standard interface for board fans (see the roadmap below).
- Some drivers show a channel but do not let its value be read (for example `dell_smm`): the firmware manages it and DLLM leaves it alone.

## How it is built

### Safety
- The agent runs without privileges and writing a fan needs root, so a small **privileged helper** (`dllm-fan`, installed with `dllm fan setup`, limited `sudoers`, like the ones of the
  fixed IP and the firewall) accepts only valid `hwmon` paths and a percentage, and every order carries a **time to live**: if the agent dies or freezes the order expires and the channel
  goes back to the firmware's automatic mode.
- **Floors and critical channels:** a pump (an AIO or a custom loop) is marked critical and never goes below a minimum or stops; a fan never goes to 0 unless the user asks.
- **Hard ceiling:** any sensor at its limit forces 100 %, whatever the curve says.
- **Stall detection:** PWM up and 0 RPM raises an alert and gives the channel back to the firmware.
- **Opt-in per channel:** only the channels the user adopts are touched; everything is audited.
- The control loop lives in the **agent of each node**, not in the orchestrator: cooling must not depend on the network. The orchestrator stores the profiles and shows the data.

### Curves and the cluster's own knowledge
Curves against the distance to each component's own target, per channel, with the sources they follow (everything, CPU, GPU, disks, memory), hysteresis and slow descent, presets (quiet, balanced, performance) and curves of your own.
Because DLLM knows when a model is loaded or running on a computer, its curves are read 6 °C hotter meanwhile (**anticipation**) so the fans rise before the heat does.

### Calibrated mode (phase 2, since 0.49.54)
Press **Calibrate** on a computer (needs `dllm fan setup` there). For every writable channel DLLM:

1. **Sweeps the fan** from full speed down and back up, waiting until the readings are steady (a big fan takes seconds to change speed), and matches the channel with the fan that really *follows* it
   (the one that correlates with the percentage, not merely one that changes). It finds the maximum, where the fan **stalls** and where it **starts again**: a 3-pin fan driven by voltage
   stalls at 25-35 % and, once stopped, needs 10-15 points more to start, so the floor it proposes leaves room above that point. A fan with no tachometer gets a conservative floor (30 %).
2. **Detects what does not answer.** A 3-pin fan on a PWM header just runs at full speed: the channel moves nothing and DLLM says so. With *try the other signal mode* ticked, a header whose chip lets software
   switch it (`pwmN_mode`) is tried in DC and the original mode is put back afterwards; if it answers, the proposed profile keeps the header in that mode while DLLM drives it.
3. **Thermal response** (tick *with CPU load*): DLLM keeps the CPU busy at low priority (always stopped on exit; aborted if any component gets within 4 °C of its limit), puts each channel at full speed and at the floor,
   and the drop of every sensor says **which fan cools what**. A fan that cools nothing measurable gets a flat quiet curve (the safety ceiling still forces full speed near a limit). GPU load is not generated: fans of a GPU
   are learned by their own sweep.
4. **Verifies** (with load): all proposed curves drive their channels for a while; if a component still ends above its target the curves are made 3 °C more aggressive, once.
5. **Warns of dust:** the speed at the same percentage is compared with the last calibration (`fan_cal.json`); a loss of 15 % or more is flagged.

The result is a table per channel (fan, maximum, stall, start, floor, what it cools, notes). Nothing is applied until you press **Apply the proposed curves**: each channel then gets a *custom curve* of its own.
On the lab the sweep of a case fan showed 2441 rpm at 100 % down to 557 rpm at 8 % without stalling, another stalled at 15 % and started again at 30 % (proposed floor 40 %), and with load none of the case fans
changed the CPU by more than 0.5 °C: it was left quiet, as the manual test had concluded.

### GPU fans
- **NVIDIA:** the fans of a card are a channel (`nvidia0/fan`, 0-100 %) driven through the driver (NVML via `ctypes`; nothing to install) by the same root helper, and given back to the card's own curve on release or when
  DLLM stops. The card publishes no tachometer through this interface, so there is no stall detection; many cards refuse less than 30 %, and then DLLM reports it and leaves the card alone.
- **AMD:** a card that exposes `pwm1` is a normal hwmon channel. RDNA3 and newer use a different interface (OverDrive fan curve) and refuse the legacy write unless it is enabled in the kernel: DLLM reports the refusal.

### Hypervisor hosts (Proxmox) and servers
`dllm agent --cooling-only` (or `"cooling_only": true` in the `agent` section of `config.json`) runs a node that appears in the Cooling tab with its temperatures and fans and can be driven like any other,
but lends no memory or threads, runs no model and is left out of every placement. A server with a BMC shows the temperatures and fans that `ipmitool sensor` reports (read-only: its firmware already regulates them).

### What was checked on three Proxmox hosts
| Board | Result |
|---|---|
| ASUS B550, Nuvoton NCT6798 | Six channels, fans and temperatures, calibration and control tested. CoolerControl was running: DLLM refuses to take a channel unless confirmed. |
| Dell OptiPlex (`dell_smm`) | CPU fan with three fixed speeds: control tested (it never goes to «off» and returns to the BIOS). Temperatures of the CPU, the NVMe and the chipset. |
| Gigabyte B550, ITE IT8688E | Temperatures and disks only: the kernel's `it87` does not know this chip («No such device»). Fan control needs the out-of-tree `it87` driver built with DKMS; DLLM says so. |

### Installing DLLM on the host from the panel
If the Cooling tab finds a virtual machine, a card offers to put DLLM on its physical host, in cooling-only mode, without leaving the panel. You can pick one of the suggested hosts (computers of the subnet with Proxmox's
web port open, and the gateway) or type its IP, then give a user and a password. The orchestrator connects once over SSH, copies its own `dllm.pyz` and installs a cooling-only service that joins the cluster
(`dllm cooling-host`, used by the panel; as root, or through `sudo` with the same password). Details:

- The password is used for that connection (and `sudo`) and **never stored**: it only exists in the environment of the `ssh` process, is scrubbed from every message and is not in the job's state, the events or the audit log.
  The cluster's join code goes through the SSH session's standard input, not on a command line.
- The host's key is accepted the first time into DLLM's own `known_hosts_cooling` and refused if it changes.
- It needs an `ssh` client on the orchestrator (Linux or macOS), and Python 3.9+ and systemd on the host. A Windows orchestrator, or a host without systemd, can use `dllm agent --cooling-only` by hand.
- A host that already runs DLLM with another role is not touched. To remove it: `dllm uninstall` on the host.

### CoolerControl and similar
DLLM detects them (and `fancontrol`, `thermald`…) and refuses to take a channel while they run, unless you confirm. It does not talk to CoolerControl's API (its credentials and versions are its own): to hand a
channel over, stop that controller for it, or confirm and let DLLM write; the audit log records it.

## Phases

| Phase | What | Status |
|---|---|---|
| 0 | Read-only: sensors, fans, channels, limits of each component, controller detection, panel tab | **0.49.52** |
| 1a | Names of your own and **identify** a channel (full speed for a few seconds, then back) | **0.49.52** |
| 1 | Linux control: privileged helper with time to live, presets, fixed speeds, custom curves, ceiling, floors, stall detection, audit log | **0.49.53** / **0.49.54** (custom curves, audit) |
| 2 | Calibrated mode: fan sweep, DC/PWM handling, thermal response, computed curves, verification, dust | **0.49.54** |
| 3 | Feed-forward on the model load, GPU fans (NVIDIA; AMD where the card allows), «cooling only» mode for hosts, BMC/IPMI (read) | **0.49.54** |
| 3b | Fan control through a BMC (vendor specific), CoolerControl API adapter, AMD OverDrive fan curve (RDNA3+) | not done |
| — | **Windows** (GPU first; board fans have no standard interface and need drivers outside DLLM's standard-library rule): researched, see [COOLING-WINDOWS](COOLING-WINDOWS.md) | roadmap |
