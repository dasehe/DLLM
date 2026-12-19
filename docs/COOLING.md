# Cooling and fan control

**Status: phase 0 (read-only) since 0.49.52; phase 1 (control, opt-in) since 0.49.53.** DLLM reads the temperatures, fans and cooling controllers of every computer and judges each component by **its own**
limits. Fan control (phase 1, Linux) is **optional and per channel**: nothing is touched until you choose a profile for a channel. The calibrated mode (phase 2) is designed below.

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

- **In a container or a virtual machine the chassis fans belong to the physical host.** DLLM says so, and phase 1 will only offer control where the channels are real and writable.
  Inside a virtual machine that owns a passed-through GPU the card's own fan is visible and could be controlled.
- **Windows** has no standard interface for board fans (see the roadmap below).
- Some drivers show a channel but do not let its value be read (for example `dell_smm`): the firmware manages it and DLLM leaves it alone.

## Design for the next phases

### Safety (phase 1, done in 0.49.52 except where noted)
- The agent runs without privileges and writing a fan needs root, so a small **privileged helper** (`dllm-fan`, installed with `dllm fan setup`, limited `sudoers`, like the ones of the
  fixed IP and the firewall) accepts only valid `hwmon` paths and a percentage, and every order carries a **time to live**: if the agent dies or freezes the order expires and the channel
  goes back to the firmware's automatic mode.
- **Floors and critical channels:** a pump (an AIO or a custom loop) is marked critical and never goes below a minimum or stops; a fan never goes to 0 unless the user asks.
- **Hard ceiling:** any sensor at its limit forces 100 %, whatever the curve says.
- **Stall detection:** PWM up and 0 RPM raises an alert and gives the channel back to the firmware.
- **Opt-in per channel:** only the channels the user adopts are touched; everything is audited.
- The control loop lives in the **agent of each node**, not in the orchestrator: cooling must not depend on the network. The orchestrator stores the profiles and shows the data.

### Curves and the cluster's own knowledge
Curves of temperature against percentage per channel, with the sensor (or the maximum of several) they follow, hysteresis and delays, and presets (quiet, balanced, performance).
Because DLLM knows when a model is being loaded or is generating, a curve can also **anticipate the heat** (feed-forward on the load) and stay quiet when idle.

### Calibrated mode (phase 2)
1. **Discover** the channels and which sensors react to each fan.
2. **Sweep each fan** by steps and measure RPM against PWM: the value where it starts and where it stalls, the maximum, and the channels that control nothing.
3. **Thermal response under load:** with a load generated by DLLM itself (with the user's confirmation and an abort near the limit), move one fan at a time and measure how much each sensor
   changes. This says **which fan cools what** and builds a simple temperature-against-speed model.
4. **Compute the curves:** the lowest speed that keeps every sensor under its target, balanced between quiet and cool with one control.
5. **Verify** for a few minutes under load and raise the curve by itself if it falls short.
6. **Say what does not help:** a fan that barely moves any temperature is left quiet, and the same PWM giving fewer and fewer RPM hints at dust.

On the lab this is exactly what a manual test concluded: case fans at 27 %, 54 % and 100 % changed a passed-through GPU by only 1-3 °C, so the chassis stays quiet.

### Hypervisor hosts (Proxmox) and servers
The fans of a virtual machine's host are only reachable from the host. A light **«cooling only» mode** (no inference, no llama.cpp) will let DLLM run on a hypervisor or a bare-metal server
just for this section. Servers with a BMC (IPMI) are detected and flagged; managing their fans through it is planned.

## Phases

| Phase | What | Status |
|---|---|---|
| 0 | Read-only: sensors, fans, channels, limits of each component, controller detection, panel tab | **0.49.52** |
| 1a | Names of your own and **identify** a channel (full speed for a few seconds, then back) | **0.49.52** |
| 1 | Linux control: privileged helper with time to live, presets and fixed speeds, ceiling, floors, stall detection | **0.49.53** (custom curves and an audit log are still to come) |
| 2 | Calibrated mode: fan sweep, thermal response, computed curves, verification | planned |
| 3 | Feed-forward on the model load, GPU fans (NVIDIA, AMD), «cooling only» mode for hosts, BMC/IPMI, CoolerControl adapter | planned |
| — | **Windows** (GPU first; board fans have no standard interface and need drivers outside DLLM's standard-library rule) | roadmap |
