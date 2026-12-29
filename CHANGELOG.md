# Changelog

Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioned with [SemVer](https://semver.org/).

## [Unreleased]

## [0.50.4] - 2026-12-29

### Added
- **Pause a computer** from its card in Monitor (also in simple mode): DLLM leaves it at once — its models move to other computers or wait, freeing its GPU and RAM — and gives it nothing until **Resume**, when they come back. It is the node's *enabled* setting, which before only affected later loads. While a computer is paused, a notice at the top of every page says so and offers **Resume**.

## [0.50.3] - 2026-12-27

### Fixed
- Installing again right after uninstalling could move DLLM to other ports (8081, 50052): connections still closing were taken for another program using them.

## [0.50.2] - 2026-12-26

### Changed
- Authorship and copyright notices name the author by the handle **dasehe**. Licence unchanged: AGPL-3.0-or-later.

## [0.50.1] - 2026-12-26

### Fixed
- `dllm uninstall --dry-run` (without `--gui`) really uninstalled. It now only says what it would do.
- On Linux, every DLLM update of a node left one more `systemd-inhibit` process running (the agent restarts with the same PID, so the old lock never ended). The lock now ends with the agent that took it.

## [0.50.0] - 2026-12-26

### Removed
- **DLLM's own Cooling section**: sensor reading, fan control and calibration, the Windows LibreHardwareMonitor bridge, the cooling-only installation on hosts, `dllm fan` and `dllm cooling-host`. Fans DLLM was driving return to the firmware when the agent restarts (on Windows, restart the computer). Computers installed only for cooling lend nothing and are not shown: uninstall DLLM there. `dllm uninstall` removes the old fan helper.

### Added
- **PFC tab**: link [PFC](https://github.com/dasehe/PFC) servers with their address and API token to see their data and open or embed their panel. DLLM only reads; it manages nothing. A button launches PFC's official installer on a server over SSH (or copy the command).

## [0.49.89] - 2026-12-25

### Changed
- Roadmap: recorded the parked idea of integrating with PFC for cooling monitoring and control.

## [0.49.88] - 2026-12-23

### Fixed
- The vision projector did not go back to its computer when that one returned if the model filled the memory where it ran: it now looks only at whether that GPU can take the projector.

## [0.49.87] - 2026-12-23

### Added
- **The vision projector on the GPU of a computer the model does not use** (model setting *Vision projector* → *GPU of …*, also in the model's row in Home). E.g. a small model on the orchestrator's processor with its projector on another computer's GPU. If that computer is off, in use or lacks room, the projector runs on the orchestrator's CPU; when it can take it again, the model is reloaded to move it back.

## [0.49.86] - 2026-12-23

### Added
- **A computer somebody is using.** Each node reports how much GPU memory programs other than DLLM take. DLLM no longer plans over it, and each node has *When someone is using this computer*: **leave it to them** (default on Windows: after 20 s of more than 2 GiB in use, its models move to other computers, or wait, and come back 90 s after it is free), **use only the free memory** (default elsewhere) or ignore them. Home and Monitor show which computer is in use.

## [0.49.85] - 2026-12-23

### Fixed
- Repairing a half installed llama.cpp on Windows failed with *access denied* (a loaded DLL cannot be deleted): the whole copy is now installed next to it and used from then on.

## [0.49.84] - 2026-12-23

### Fixed
- A llama.cpp download cut halfway (the agent restarting for a DLLM update) left a folder without the GPU library that was then taken as installed: the node ran on its processor while the panel still showed its GPU. It is now installed aside and moved into place only when whole, and an incomplete folder is downloaded again (choose the node's backend again to repair it).
- A node whose llama.cpp does not offer its GPU is planned as a processor, and the plan says so.

## [0.49.83] - 2026-12-23

### Fixed
- Newer llama.cpp builds (b13418) write their version differently and DLLM could not read it: it did not know which build it had, so the projector stayed off the nodes' GPUs and nodes with a different build were neither detected nor updated.

## [0.49.82] - 2026-12-23

### Changed
- **The vision projector can run on a node's GPU** with llama.cpp b13095 or later (before, only on the orchestrator's GPU, or on its CPU when it had none). llama.cpp fixed the crash that forced it; reproduced with gemma4 on the old build and checked on the new one.

## [0.49.81] - 2026-12-23

### Fixed
- The new split when a chosen computer appears was looked at only once, a few seconds after it connected; a computer still starting up may not look useful then, and the model stayed as it was. It is now looked at again every 30 s for a few minutes, and the log says why when it is left alone.

## [0.49.80] - 2026-12-23

### Changed
- A model with several chosen computers **loads at once with the ones that are on** (GPU, plus RAM if needed) and is **split again by itself when another of them appears**, if it then runs better with it (requests wait in the queue while it reloads). This replaces the 60 s wait of 0.49.79. Home shows which chosen computer it is running without. After a restart it also loads with part of them (after 15 s).

## [0.49.79] - 2026-12-23

### Fixed
- A waiting model with several chosen computers loaded as soon as the first one appeared (in part on its RAM, and it stayed there). It now waits up to 60 s for the others before loading with what there is.

## [0.49.78] - 2026-12-23

### Fixed
- A model waiting for computers that were off when they were chosen never loaded when they were switched on: they were remembered by their address and, once connected, they are known by their name.
- Simple mode asked those computers to use only their RAM (their GPU was not known while off). It now chooses the computers only and each one lends what it normally does (new target device `auto`). A model pinned with 0.49.77 and computers ticked has to be unloaded and loaded again.

## [0.49.77] - 2026-12-23

### Changed
- Simple mode, **slots and pinning** (replaces the *One always ready…* card of 0.49.76): each model chooses its context, computers (automatic or ticked), slot (replace one or a new one) and **📌 Pin**. A pinned model keeps its slot and settings, waits for its computers and comes back after a restart; it can be pinned or unpinned in *In use now*, and unloading it removes the slot. The model list folds up (each model is one line that opens, with a filter and scroll when there are many). A note points to Advanced mode for the rest.
- A restored model goes back to the same slot number. New `POST /api/slot/pin`.

### Fixed
- The placement measured by the automatic load was fixed to the model like a manual choice, so it did not move elsewhere if one of those computers went away. It is now only the starting placement.

## [0.49.76] - 2026-12-22

### Added
- Simple mode, **One always ready, a bigger one when more computers are on**: a small model stays on one computer and a bigger one loads by itself when the computers you tick are switched on.

### Changed
- A model whose chosen computers are not connected shows **Waiting for …** instead of an error.
- After a restart, when every model has its computers chosen by hand, each one loads as soon as its own are there: an absent computer no longer delays the others (before, up to 2 minutes).

## [0.49.75] - 2026-12-22

### Changed
- **Monitor** is also part of simple mode (without the node *Configure* button).

## [0.49.74] - 2026-12-22

### Changed
- Simple mode, context: sizes from 4K to 128K (only those below the model's limit), **Model maximum** and **Largest that fits** (the biggest context the computers can hold with that model, shown in tokens). The choice is no longer lost when the page refreshes.

## [0.49.73] - 2026-12-22

### Fixed
- Spanish texts of simple mode, which 0.49.72 was published without: a test replaced the repository's translation file with the published one while running. It now works on a copy.

## [0.49.72] - 2026-12-22

### Added
- **Simple mode (the default view).** A **Home** page with what is in use, your models (context *Normal* / *Long* / *Very long*, **Load**, and whether it fits on GPU, needs RAM or does not fit) and a model search whose **Download** picks the file that suits your computers. Besides Home it shows only Chat and About; **Advanced mode** brings back every tab and option.
- Chat in simple mode shows only the test chat (the terminal and tools sections are advanced).
- **Automatic load** (`POST /api/load` with `"auto": true`, what Home uses). The first time a model is loaded at a given context with nothing else in memory and more than one possible placement, DLLM measures them and keeps the fastest (it can be skipped), and remembers it for the same computers. After every load it asks the model something and shows that it answers, and at what speed.

## [0.49.71] - 2026-12-22

### Changed
- **Smart App Control: a clear warning and a button to the exact Windows screen.** The browser wizard shows the warning from the first step, with *Open Windows Security* (opens `windowsdefender://smartapp/`, the Smart App Control page) and *Check again*. The terminal installer offers to open it and checks again. With `--yes` and Smart App Control on, nothing is downloaded. DLLM never turns it off itself. Windows offers no per-program exception.
- The warning says that evaluation mode can already block, and that turning it off cannot be undone on *many* versions of Windows (a recent build still offered to turn it on again).

## [0.49.70] - 2026-12-22

### Changed
- **Only what can work is offered.** The llama.cpp backends shown for a computer are now the ones it can use: CUDA with an NVIDIA card and a new enough driver; ROCm with an AMD card (on Linux only with its runtime installed; on Windows experimental); SYCL only for Intel cards on Windows, experimental (the official Linux package has no `rpc-server`); Vulkan with any GPU; CPU always. What a node is running now is always shown.
- The card to install DLLM on the physical host is only shown if the orchestrator can do it (not on Windows or without an `ssh` client).

### Removed
- The winget draft, which could not work (a `.zip` package needs a nested installer and DLLM has none).

## [0.49.69] - 2026-12-22

### Fixed
- **On a phone the Logs tab was wider than the screen** (the model selector grew with long model names).
- **A model kept on the orchestrator alone waited for nodes before being restored.** With no node connected, the restore after a restart waited the whole waiting time before loading a model that needs none.
- **The Docker draft did not keep its configuration** (the volume was mounted where DLLM does not write) and had no way to get llama.cpp. The image is now Ubuntu 24.04 with `DLLM_HOME=/data`, installs llama.cpp with `setup` once and then runs; built and tried: download, load on the CPU, answer and restore after a restart.

## [0.49.68] - 2026-12-22

### Fixed
- **A model could stay in ERROR after a node came back.** A node that was unreachable when its model was taken down still held it in memory, and the retry planned at once with that low figure («does not fit») and was not tried again. Before planning after a failure, a recovery or a replacement, DLLM now tells every reachable node to let go of the model's rpc-server and waits for stable free-memory reports.

## [0.49.67] - 2026-12-21

### Fixed
- **Calibrate placement listed candidates that then did not fit.** Each candidate was planned with the free memory the nodes had reported while the previous one was still loaded. After unloading, DLLM now waits until every node has reported again and its free memory has stopped growing. On the lab, the six candidates for a 26 GiB model all load (before, three failed).

## [0.49.66] - 2026-12-21

### Fixed
- **An unattended node installation ended with a crash.** With `--yes` and no join code the installer asked to confirm the pairing with no keyboard attached and failed with `EOFError`, although DLLM was installed and running. It now says how to claim the computer and confirm with `dllm pair`; nothing is ever accepted by itself.
- **A download could take a node out of the plans.** A link measured while the orchestrator was downloading a model reads low; a low reading taken then no longer replaces a good previous one, and without a previous one it is measured again at the next plan.
- **Two containers of one computer counted its integrated GPU twice.** They are recognised as the same computer (same physical disks) and only one lends the GPU; the other can still lend RAM.

## [0.49.65] - 2026-12-21

### Fixed
- **A cooling-only computer no longer shows up in *Management → Models*.** Plans listed it among the excluded nodes («cooling only»), and the resources table and the placement calibration counted it. They now ignore it completely: it is only in the Cooling tab.

## [0.49.64] - 2026-12-21

### Fixed
- **Cooling-only computers no longer appear in *Nodes* or *Monitor*.** A computer installed in cooling-only mode (a hypervisor host, a server) lends nothing and runs no model, so it is shown only in the **Cooling** tab, where it gets a *Remove from the cluster* button. It is no longer counted in the node totals, and it stops reporting GPU advice («the llama.cpp CPU build does not offer your GPU»).
- **«Virtual Display Driver» was reported as an unused GPU on Windows nodes.** Virtual monitors added by game-streaming and remote-desktop tools (Virtual Display Driver, IddSampleDriver, Meta Virtual Monitor, Spacedesk, Amyuni, Sunshine, Citrix indirect display, DisplayLink…) are now ignored, as the virtual adapters of virtual machines already were.

## [0.49.63] - 2026-12-20

### Changed
- The Cooling section is marked **experimental** in the panel (a notice at the top of the tab and a badge), in `docs/COOLING.md` and in the README, until it has been tested on more machines. It was already off by default and nothing moves until a profile is chosen for a channel.

## [0.49.62] - 2026-12-20

### Added
- **Dell BIOS fans (`dell_smm`) can be driven.** A Dell desktop's fan has a few fixed speeds (off, low, high), its value cannot be read back (the driver answers «no data» until it is written once) and it goes back to the BIOS with its enable switch. DLLM now recognises it as a *discrete* channel: it is offered as writable, it never asks for less than 40 % (below that the driver picks state 0, which is **off**: profiles, fixed speeds and the calibration sweep all respect it), and the helper gives it back through the enable switch when the value cannot be restored. Checked on a real Dell desktop: the CPU fan went from 820 to 1858 rpm in 12 s and returned to the BIOS by itself.
- **Driver hints by board maker** when a computer shows no fan channel: Gigabyte (ITE IT86xx: newer boards need the out-of-tree `it87`), ASUS (`nct6775`), ASRock, MSI (`nct6687d`), and whether the kernel has the module to try. Found on a real Gigabyte B550 (IT8688E): the kernel's `it87` answers «No such device».

## [0.49.61] - 2026-12-20

### Fixed
- **Windows PowerShell bridge (0.49.60) did not read its commands.** Run for the first time against the real LibreHardwareMonitor library on a Windows 11 virtual machine, the bridge started and said it was ready but never answered: `[Console]::In.ReadLineAsync()` never completes when polled in Windows PowerShell 5.1. It now reads a `StreamReader` over the raw standard input. Checked on the real library: it starts, answers `scan`, `set` (an unknown identifier is refused), `default` and an unknown command, and exits cleanly on `quit`. A list of one sensor that PowerShell writes as a bare object is read as a list.

### Notes
- Still unchecked on real hardware: the controls of a physical Super I/O chip (a virtual machine has none) and the PawnIO driver.

## [0.49.60] - 2026-12-20

### Added
- **Fans and temperatures of a physical Windows computer (experimental).** DLLM ships no driver: it uses the library of **LibreHardwareMonitor** (open source) with its driver **PawnIO**, which the user installs. A small PowerShell bridge (`dllm/winlhm.py`) loads the library and talks to DLLM in lines of JSON: it reads the CPU package, the disks, the memory, the board's chip, the fans and the controls, and moves a control at a percentage with a deadline. The bridge gives a control back to its firmware when the deadline passes (DLLM froze), when its input closes (DLLM died) and when it exits. The same profiles, curves, calibration, stall detection and audit as on Linux work through it (`fanctl` drives the bridge instead of the sudo helper). The Cooling tab offers **Download the library** (from the project's own releases, checked against the SHA-256 GitHub publishes for the asset, unpacked without paths that leave the folder); the driver is installed by the user. A virtual Windows says so and points to its host, as a Linux guest does. `GET /thermal` of a Windows node carries `lhm` (installed / started); agent `POST /fan/lhm`, `POST /api/thermal/lhm`.
- `dllm fan status` on Windows.

### Notes
- The PowerShell bridge has been checked with a fake and the download against the real release, but **not yet run against the real library** on a Windows machine; its first run on one is what the docs ask to confirm.

## [0.49.59] - 2026-12-20

### Changed
- [Cooling on Windows](docs/COOLING-WINDOWS.md): results measured on the lab's Windows 11 virtual machines. NVIDIA fan control through `nvml.dll` **works** on Windows (set, read back, return to the card's own curve); AMD reading through ADL works; a Windows VM sees no host sensors; the disks of a VM report zeros. Plan updated. Documentation only.

## [0.49.58] - 2026-12-20

### Added
- [Cooling on Windows: research and plan](docs/COOLING-WINDOWS.md): what Windows gives natively (NVIDIA, disks, ACPI zones), what needs a driver or a maker's SDK (CPU, fans, board), how LibreHardwareMonitor, HWiNFO and FanControl fit, a plan in four steps, Windows virtual machines and hosts, and what to test in the lab first. Documentation only.

## [0.49.57] - 2026-12-20

### Fixed
- Cooling on Windows and macOS: the scan no longer assumes Linux files; it reads the NVIDIA cards (`nvidia-smi`) and says that board sensors and fans are on the roadmap, instead of failing.
- The notes of the Cooling tab no longer mention features as «planned» that already exist (privileged helper, BMC reading).

## [0.49.56] - 2026-12-20

### Added
- **Put DLLM on the physical host of a virtual machine from the panel.** When the Cooling tab finds a virtual machine, a card offers to install DLLM on the host in cooling-only mode: it looks for the likely hosts (computers with Proxmox's web port open on the subnet, and the gateway) or you type the IP, you give a user and a password, and the orchestrator connects **once** over SSH, copies its own `dllm.pyz`, and runs `dllm cooling-host` there (as root, or with `sudo` using the same password), which installs the service and joins this cluster. The host then shows its CPU, fans and sensors in the tab. The password goes only in the environment of the `ssh` process (through a throw-away askpass script that never contains it), is scrubbed from every message, never written to disk, logged or kept in the job state, and the join code travels through stdin, not on a command line. The host key is accepted the first time into DLLM's own `known_hosts_cooling` and refused if it changes. `GET /api/thermal/host`, `POST /api/thermal/host/scan|install`; needs an `ssh` client on the orchestrator (Linux or macOS; Windows orchestrators install the host by hand with `dllm agent --cooling-only`) and Python 3.9+ and systemd on the host. A host that already has another DLLM role is never overwritten.

## [0.49.55] - 2026-12-20

### Changed
- Cooling: on a virtual machine the note now says what to do (install DLLM on the physical host with `dllm agent --cooling-only` and add it to the cluster) instead of only saying that the sensors belong to the host.

## [0.49.54] - 2026-12-20

### Added
- **Calibrated mode (cooling phase 2).** *Calibrate* on a computer sweeps each writable fan channel (speed against percentage, waiting until the readings are steady), finds the fan that really follows the channel, where it **stalls** and where it **starts again** (a 3-pin fan driven by voltage starts late: the floor leaves room above that point), detects channels that move nothing (a 3-pin fan on a PWM header; with *try the other signal mode* it switches a header that allows it to DC and puts the original mode back), and fans with no tachometer (conservative floor). Optionally **with a CPU load made by DLLM** (stopped on any exit and aborted near a limit) it measures which sensors each fan cools, flags fans that barely cool anything (kept quiet) and warns of **dust** (a clear loss of speed at the same percentage since the last calibration). It proposes a curve per channel; nothing is applied until you press *Apply the proposed curves*. `POST /api/thermal/calibrate`, agent `POST /fan/calibrate`; progress and results in the panel.
- **Custom curves** (2–12 points, distance to the component's own target against percent) and an **audit log** (`fan_audit.log`, shown in the panel) of what DLLM did with each fan.
- **Anticipation (cooling phase 3).** While a model is loaded or running on a computer, its curves are read 6 °C hotter so the fans rise before the heat does (switch off per profile with `anticipate: false`).
- **GPU fans.** An NVIDIA card's fans are a channel of 0–100 % driven through the driver (NVML, with `ctypes`: nothing to install) by the same helper, and given back to the card's own curve (`nvidia:N`). Tested on an RTX 3060 in a VM. AMD cards that expose `pwm1` work as any hwmon channel; RDNA3 and newer refuse the legacy write when the OverDrive feature is off: DLLM says so, leaves the card with its firmware and does not insist.
- **Cooling-only mode** for hypervisor hosts and servers: `dllm agent --cooling-only` (or `"cooling_only": true` in the agent section of `config.json`) shows the computer in the Cooling tab and lets DLLM drive its fans, but it lends no memory or threads and never runs a model (it is excluded from every placement). Tested on a Proxmox host.
- **BMC / IPMI** (read-only): with `ipmitool` and `/dev/ipmi0` the temperatures (with the thresholds the BMC declares) and fans are listed; fan control through a BMC is vendor specific and the BMC already regulates them.

### Changed
- **The helper reports what the hardware refuses.** `dllm-fan set` handles each order on its own, never leaves a channel half-driven when a chip refuses a write (everything it changed is put back) and answers with the reason per channel; the control stops insisting on a channel the chip refuses. It also saves the state before writing and starts its watcher first, so even a single order is always given back. **Re-run `dllm fan setup`** to update an installed helper.
- A control channel is "writable" for the helper when the file is root-writable and its sysfs is not read-only (an unprivileged agent could not tell before).

## [0.49.53] - 2026-12-19

### Added
- **Fan control (phase 1, Linux, opt-in per channel).** Each writable control channel has a **Control** cell: *Quiet / Balanced / Performance* curves or a *Fixed* speed, following everything or only CPU, GPU, disks or memory, and *Back to automatic* to give it back. Curves are drawn against the distance of each component to **its own target temperature**, so they fit any hardware. Safety: any component within 4 °C of its limit (or hot/critical) forces 100 % whatever the curve says; a fan never stops unless asked, a channel marked as pump never goes under 40 %; speed goes up at once and comes down in steps and with a hysteresis (no hunting); a fan that does not turn at ≥30 % for 4 readings is given back to the firmware; no readable sensor also gives the channel back; DLLM refuses to take a channel while another controller (CoolerControl, `fancontrol`…) runs unless the user confirms. The loop runs in the agent (or the orchestrator for its own computer), independent of the network, with the profiles stored on that computer and resumed at start. The helper (`dllm-fan set SECONDS PWM=PERCENT… | restore PWM…`) keeps a deadline per channel and a detached watcher that gives the original mode and value back when it is not renewed (every 3 s, 15 s of life), so if DLLM dies or freezes the firmware takes over again within seconds (tested with `kill -9` on real hardware). `POST /api/thermal/profile`, agent `POST /fan/profile`.

### Changed
- The fan helper's command is now `dllm-fan set SECONDS PWM=PERCENT… | restore PWM…` (a watcher per channel with a renewable deadline) instead of `boost`; **re-run `dllm fan setup`** on a computer where you had installed the previous one (until then the panel asks for it).

## [0.49.52] - 2026-12-19

### Added
- **Names of your own and fan identification.** Every sensor, fan and control channel has a ✏️ to give it a name (shown in bold, the original name in brackets; stored in the cluster options, per computer). **Identify** puts one channel at full speed for 20 s and says which fan sped up (**Identify one by one** walks through all of them, asking the name each time). Writing to a fan needs a one-time permission, `dllm fan setup` (a root helper `dllm-fan` with a sudo rule limited to it, like the fixed-IP one); the helper accepts only `hwmon` `pwmN` files, saves the mode and value the channel had, and a detached timer gives them back even if DLLM stops. `POST /api/thermal/name|identify|restore`; agent `POST /fan/identify|restore`.
- **Cooling section (phase 0 of fan control, read-only).** *System → Cooling (experimental)* adds a **Cooling** tab with the temperatures, fans, control channels and other cooling controllers of every computer of the cluster. Each component is judged by **its own limits**, taken from what it declares: the `hwmon` thresholds (CPUs, NVMe drives, GPUs, memory), `nvidia-smi`, the kernel thermal zones (boards whose chip publishes none), `smartctl` for SATA disks, and only when nothing declares a limit, a conservative default by class marked «assumed». From the limit it derives a target temperature (limit minus 7 °C for CPUs, 8 °C for GPUs, memory and storage, 10 °C for the rest). It detects other controllers already running (CoolerControl, fancontrol, thermald…) and says when a computer is a container or a virtual machine, whose chassis fans belong to the host. It adapts to any hardware: unknown chips are classified by their labels, channels are described by how they can be driven (with or without an enable switch, DC or PWM, other ranges than 0-255, chip curves, RPM targets). It never writes to a fan. Agent route `GET /thermal`, panel route `GET /api/thermal`. Design, safety rules and the next phases (control, calibrated mode, hypervisor hosts) in [docs/COOLING.md](docs/COOLING.md); Windows is on the roadmap.

### Fixed
- **Two active orchestrators that never resolved.** After the active orchestrator was restarted within a few seconds, both could end up in command, each holding a different part of the nodes, and nothing fixed it. An orchestrator only stepped aside when it had lost *every* node, but it kept the agent of the other orchestrator (a machine that is orchestrator and node at once) leased, which counted as «held». Now only the nodes that are not orchestrators of the group tell who is in command. Found while testing the Cooling section on the real lab.
- NVIDIA drivers that print decimals (`32.16 C`) made the temperature of the card unreadable.

## [0.49.51] - 2026-12-17

### Changed
- The [real-lab test](docs/REAL-LAB-TEST.md) no longer contains network details (addresses, host names): only the vAI machines, with the screenshots' addresses hidden. It also explains how the placement calibration works and how the day went. The example address in the `dllm expose` tests and docs is now one of the reserved documentation range.

## [0.49.50] - 2026-12-17

### Fixed
- **The fixed cluster IP and the firewall helper were not found on Ubuntu 24.04.** `dllm vip status` said «Permission to set it: no» although the helper worked, so the active orchestrator never put the fixed IP on its card. On that release `/etc/sudoers.d` is readable only by root, so a normal user could not see DLLM's rule file there and assumed it was missing; the firewall helper used the same check. When the directory cannot be read DLLM now asks `sudo` itself whether the helper is allowed. Found on the real lab, where the standby took over correctly but the fixed IP stayed unassigned.
- **A model that cannot load says why.** The panel showed the last, generic line of llama-server's output («exiting due to model loading error»); it now shows the line that explains it and, when a tensor is missing (an old or unusual conversion of the model, such as the 2023 Mixtral GGUFs), suggests downloading a recent file.

### Added
- [Real-lab test](docs/REAL-LAB-TEST.md): a 70B model across seven mixed computers, a 46.7B mixture of experts on different sets of devices, four models at once, users and permissions, high availability with a power cut, and placement calibration, with real screenshots.

## [0.49.49] - 2026-12-17

### Added
- **Choose where the panel and the API listen, without reinstalling.** *Settings → Network access* offers **only this computer**, **the whole network** or **one address of this computer** (the list shows each card's address, so a computer with a LAN card and a VPN can listen only on the LAN). The same from a terminal: `dllm expose` shows it and `dllm expose network`, `dllm expose local` or `dllm expose --ip ADDRESS` change it, also when DLLM is stopped. Leaving this computer creates the API key if there is none (shown once). DLLM restarts itself in a few seconds, because a listening socket cannot change address on the fly. Two safeguards: a member of a high-availability group cannot go back to «only this computer» (the other orchestrators and the nodes reach it over the network), and limiting the panel to this computer from another computer asks for confirmation first. Until now the only way was `--expose` at install time or editing `config.json` by hand; while testing the lab the panel could only be read through SSH.

### Fixed
- A test of the start-with-the-computer status failed on Python 3.13 and later (it hid the unit file along with the «linger» file, because `Path.exists()` now goes through `os.path.exists`). Only the test changes.

## [0.49.48] - 2026-12-17

### Fixed
- «Found but not used» no longer lists two things the node cannot use: the virtual display adapter of a virtual machine (QEMU's standard VGA, which `lspci` shows as «Device») and a card the host keeps for passthrough (`vfio-pci`), which a container sees through `lspci` but cannot open. Both showed up on the real lab (a VM with the CPU build and two containers on a host whose Quadro K600 is passed to another VM) with advice that did not apply.

## [0.49.47] - 2026-12-17

### Changed
- «Found but not used» explains the Windows error codes 43 (a GPU passed through to a VM that Windows stopped) and 28 (no driver) as well as 10. Checked on a real Windows VM with a Quadro K600 and an Intel UHD 630 passed through: both are reported with the device error.

## [0.49.46] - 2026-12-17

### Added
- **DLLM now says when a GPU is there but is not being used.** A node asks the operating system (Windows: `Win32_VideoController`; Linux: `lspci` and the kernel driver) for its physical GPUs and compares them with what llama.cpp offers. Each one that is not offered is shown on the node card as «Found but not used», with the reason and what to try: the Windows device error (e.g. code 10, «the device cannot start»: fix the driver), a missing kernel driver, the CPU build of llama.cpp installed («Install and switch» to the Vulkan/CUDA build) or a backend that does not see it. Found on a Windows VM with a Quadro K600 and an Intel UHD 630 passed through whose drivers failed to start: DLLM only reported the CPU and said nothing about the two GPUs.

## [0.49.45] - 2026-12-17

### Fixed
- **The process cleanup (uninstaller, `dllm uninstall`, update) could miss DLLM processes on Linux when `ps` truncates long command lines** (found on the GitHub runner, where `ps` cut a command at 80 columns and the program name was lost): it now asks for the full line (`ps -ww`).

## [0.49.44] - 2026-12-16

### Fixed
- Tests that depended on the machine: the floating-IP test assumed the computer was on 192.168.1.x (the GitHub runner is on 10.0.128.0/20, so the release workflow failed) and the process-cleanup test did not wait for the new process to appear in `ps` and now reports what it saw if it never does. No product change.

## [0.49.43] - 2026-12-16

### Fixed
- Tests: `test_autostart` leaked a patch (two patches of the same attribute were undone in the wrong order), which made three `test_syslibs` tests fail when the whole suite runs in one process (as the release workflow does); and the calibration test treated the index 0 of the fastest row as «no result». Found running the full suite on a clean VM before the release.

## [0.49.42] - 2026-12-16

### Fixed
- **Speculative decoding (draft model) did not work with recent llama.cpp builds** (found testing it with real models for the first time): `--draft-max`/`--draft-min` were removed in favour of `--spec-draft-n-max`/`--spec-draft-n-min`, and a draft model is only used if `--spec-type draft-simple` is given. DLLM asks the binary which names it has and uses the right ones, so older builds keep working. Measured: Qwen2.5 1.5B with a 0.5B draft, 87 % of the draft tokens accepted (slower on a CPU-only machine because the draft shares the CPU; the documentation says so).

## [0.49.41] - 2026-12-16

### Changed
- **More real screenshots from the new lab** (two orchestrators, each with its nodes, merged into one high-availability cluster with seven nodes: Linux and Windows VMs, LXC containers with the integrated GPU, CUDA and Vulkan GPUs): Monitor with a 7B model on six computers, Nodes, Cluster before and after switching off the orchestrator in charge (takeover in about 20 s), Models with the placement and the panel chat with its live details.
- The chat summary said «media» in the English panel: now «average».

## [0.49.40] - 2026-12-16

### Changed
- New real screenshot of the Monitor with one 32B model spread over **six computers at the same time** (CUDA RTX 3060, a Vulkan RX 7600 XT passed through to a VM, an integrated GPU and three CPU nodes), in `USAGE.md`.

## [0.49.39] - 2026-12-16

### Fixed
- When DLLM is installed as the Windows SYSTEM account the startup task is now registered for `NT AUTHORITY\SYSTEM` (the name derived from the environment, «MACHINE\MACHINE$», cannot be registered).

## [0.49.38] - 2026-12-16

### Fixed
- The installer did not recognise the Windows SYSTEM account as an administrator, so the 0.49.37 fix for its startup task was never reached: it now does.

## [0.49.37] - 2026-12-16

### Fixed
- **DLLM installed as the Windows SYSTEM account did not start with the computer.** The startup task used the S4U logon type, which SYSTEM cannot use, so the installer fell back to «at logon» and after a reboot nobody logged in and DLLM stayed stopped (found in the real lab with two Windows VMs installed through a remote agent). For the SYSTEM account the task is now registered as a service account that starts with the machine.

## [0.49.36] - 2026-12-15

### Changed
- **Real screenshots in the documentation**, taken in the real lab (RTX 3060 on CUDA, RX 7600 XT on Vulkan, an integrated GPU, a CPU node and three orchestrators — two of them Windows): Monitor with a model split across the CUDA and the Vulkan GPU generating, Nodes, node settings, Models (with a real placement calibration), model library, Connect, Cluster (high availability, including the warning for a Windows orchestrator on DHCP), Logs and Users. IP addresses are replaced with examples. The other captures remain simulated and say so.
- The model table showed Spanish «peticiones» and «media» in the English panel: now «requests» and «avg».

## [0.49.35] - 2026-12-15

### Fixed
- `dllm chat`: a user and password given explicitly (`--user`, `DLLM_USER`/`DLLM_PASSWORD`) are always checked by the orchestrator; a saved session is only reused when none is given (before, a wrong password for the saved user was accepted).

## [0.49.34] - 2026-12-15

### Fixed
- **A power cut right after an update left an empty `dllm.pyz` and the service flapped forever.** The new package was renamed into place without being flushed to disk first, so after a hard power-off (found in the real lab, three minutes after updating from the panel) the file existed with length 0 and `systemd` restarted a program that exited immediately. The update (and the installer's copy of the program) now writes to a temporary file, flushes it to disk, renames it and flushes the folder.

## [0.49.33] - 2026-12-15

### Fixed
- **The GPU of an orchestrator + node machine was lost to the other orchestrators of an HA cluster.** The agent of a machine that is both (installed with the «orchestrator and node» role) accepted and listened only on `127.0.0.1`, because the orchestrator never gave its own agent the list of orchestrators (it only does for remote nodes). In a cluster, when that machine went down and came back as a standby, the orchestrator in charge never saw its node again (found in the real lab: the CUDA GPU of the first orchestrator stayed unused after a takeover). Now such an agent starts with the cluster's other orchestrators accepted and announced to (and a leased node, like any other), and the orchestrator keeps its own agent's list up to date.

## [0.49.32] - 2026-12-15

### Fixed
- **A Windows orchestrator that uses DHCP lost its own address when it took control.** Adding the floating IP with `New-NetIPAddress` on a DHCP card switches DHCP off, so the computer fell back to a 169.254.x.x address and became unreachable (found in the real lab with a Windows 11 orchestrator on standby: after taking over it vanished and the next one had to take over). DLLM now checks first: on a DHCP card it does **not** touch the network card and reports why («give it a fixed IP on this network card to use the floating IP»); if it cannot check, it changes nothing.

## [0.49.31] - 2026-12-15

### Fixed
- **`dllm chat` reused the saved session of another user.** With `DLLM_USER`/`--user` naming a different user than the one saved (or with a wrong password), it still chatted as the saved user. A saved session is now used only when no user is asked for or it is the same one; otherwise it signs in again (and the orchestrator checks the password and the `terminal` permission). Found in the real-lab test.

## [0.49.30] - 2026-12-15

### Changed
- **New screenshots of the panel in the documentation**, taken from the current interface: Monitor, Nodes, node settings, Models (run and library), model parameters, Users and Roles, Connect, Backup, Cluster (high availability), Notifications, Logs, System (HTTPS and network classification), About, and the Chat tab (terminal chat, tools and the test chat with its settings). They show a **simulated cluster of three computers** (the captions say so); the real-cluster benchmark captures in `BENCHMARKS.md` are unchanged. The two old «real» captures of the Models and Connect tabs were removed.
- The English panel showed Spanish «de» in «5.0 GiB de 6.0 GiB» (node cards, cluster resources, reserved memory): it now says «of».

## [0.49.29] - 2026-12-15

### Added (test chats: settings, files, tools groundwork)
- **Per-chat settings** in the panel (*Chat settings* in every chat tab: system prompt, temperature, top-p, maximum tokens, how many of the last messages are sent) and in `dllm chat` (`--temperature`, `--top-p`, `--max-tokens`, `/set NAME VALUE`, `/params`). They belong to the chat and are kept with it. These are test chats, not a front-end.
- **Files in the chats**: *📎 Attach* now also takes text files (up to 300 KB, any model); images and audio need a multimodal model (a clear message says so). In the terminal: `/file PATH` and `-f PATH` (text, png/jpg/gif/webp, wav/mp3).
- **Tools and MCP servers** (Chat tab): register, enable and test MCP servers over HTTP (initialize + tools/list, JSON or event-stream answers, optional bearer token that is never shown again). `GET /api/tool-servers`, `POST /api/tool-servers/set|delete|test` (system permission). The chats do not call the tools yet: this is the groundwork.

## [0.49.28] - 2026-12-15

### Changed (Chat tab)
- **The terminal chat settings come first** and the test chat below, and **both are collapsible** (a ▾ / ▸ in the title; the choice is remembered). Several test conversations still live in tabs of the test chat, and any of them can be popped out to its own window (the pop-out window shows only the chat).

## [0.49.27] - 2026-12-15

### Added
- **«terminal» permission.** Chatting from a terminal (`dllm chat` over SSH) is now a permission of its own that a role can have: off by default and included in the *administrator* role (operator, user and viewer do not get it). **The orchestrator enforces it**: the terminal client signs in saying so (`client: "terminal"` in `POST /api/login`) and the orchestrator refuses the session (403, and a security event in the logs) to a user without `terminal`, even if it can chat in the panel. Tick it in *Manage → Users → Roles*.

## [0.49.26] - 2026-12-15

### Changed
- **`dllm chat` asks «DLLM user:» without suggesting `admin`.** Any DLLM user with the `chat` permission can sign in (an administrator is not needed); a user without it is told so and is not let in. The last user used on that orchestrator is offered between brackets, nothing else; an empty answer asks again.

## [0.49.25] - 2026-12-15

### Changed
- **The terminal chat card is tidier**: a status badge (*Ready* / *Not prepared*) with one button (*Prepare this computer* / *Remove*) instead of a checkbox, and the three `ssh` commands in boxes, each with a *Copy* button.

## [0.49.24] - 2026-12-15

### Changed (`dllm chat` like the panel's chat)
- **The model's reasoning is shown live**, dimmed under a «💭 Reasoning» heading, and then the answer, instead of waiting in silence (`/think on|off` in the chat, `--no-reasoning` to hide it). The status line covers the time before the first token.
- **The line after each answer matches the panel's**: model · tok/s · 1st token · prompt tokens (and speed) · response tokens · reasoning · seconds.
- The status line, reasoning and statistics also appear for one-shot answers (`ssh -t host dllm chat "message"`); with piped output only the answer is printed.

## [0.49.23] - 2026-12-15

### Changed (`dllm chat` shows what the model is doing)
- While nothing has been written yet, `dllm chat` shows an animated status line with the seconds elapsed: «processing your message», «thinking… (N chunks of reasoning)» and whatever the orchestrator reports while it waits (queue, loading the model…). It disappears as soon as the answer starts. Only on a terminal: piped output and one-shot answers without `-t` stay clean.

## [0.49.22] - 2026-12-15

### Added (terminal chat prepared from the panel, with sign-in)
- **«Chat from a terminal (SSH)» in the Chat tab.** One checkbox, *Prepare this computer for terminal chat*, creates the `dllm` command in `/usr/local/bin` on the orchestrator's computer (asking once for the computer user's sudo password if it is neither root nor has passwordless sudo; the password goes straight to `sudo -S`, never stored or logged) and shows the exact `ssh` commands for this host. Unticking removes it. `GET /api/terminal`, `POST /api/terminal/setup|remove` (system permission).
- **`dllm chat` signs in with a DLLM user.** After the SSH connection, `dllm chat` asks for the DLLM user and password, checks that the user has the `chat` permission and keeps the session until it expires (`~/.dllm/chat_session.json`, mode 600; `dllm chat logout` forgets it). It no longer uses the orchestrator's local admin token, so having a shell on the computer is not the same as being allowed to chat. Without a terminal: `--api-key`, or `DLLM_USER` and `DLLM_PASSWORD`.

## [0.49.21] - 2026-12-15

### Changed (`dllm chat`)
- **The model is chosen once and remembered.** `dllm chat model` (or `dllm chat model NAME`) shows the loaded models and lets you pick; the first time, with several loaded it asks, with one it uses it, and with **none loaded it offers the installed models and loads the one you choose** (waiting until it is ready). The choice is stored per orchestrator in `~/.dllm/chat.json` and also by `/model` inside the chat. Without a terminal (`ssh host dllm chat "message"`) it never asks and prints its notes on stderr, so the answer stays clean.
- **The `dllm` command is created by DLLM itself at startup** if it is missing (installations from before 0.49.20 included): in `/usr/local/bin` when the service runs as root or has passwordless `sudo`, otherwise in `~/.local/bin`.

## [0.49.20] - 2026-12-15

### Fixed
- **`dllm chat` (and every `dllm` command) over SSH.** `dllm` was only an alias suggested in the docs, which does not exist in `ssh host dllm chat`. The Linux installer now creates a real `dllm` command in `/usr/local/bin` (or `~/.local/bin` without administrator rights), and `dllm command [install|remove]` creates it on an existing installation (`sudo python3 ~/.dllm/dllm.pyz command`). The uninstaller removes it.

## [0.49.19] - 2026-12-15

### Changed
- **The context row of *Load or simulate a model* now shows the recommended and the maximum context** for the nodes' memory (with the most the model supports), each with a button to use it: the maximum leaves no room to spare, so the recommended value is about 85 % of it, in multiples of 1024 and never above what the model supports. It appears after a simulation (picking a model simulates it automatically).

## [0.49.18] - 2026-12-15

### Changed (calibration shows what it really measured)
- **Every calibration row now says what was loaded**: layers on each GPU and on RAM and where the vision projector went (e.g. «vAI2 GPU 17 layers, vAI2 RAM 18 layers, vision on CPU»), taken from the plan that was really loaded, and the result shows the context used. Before, the rows only named the devices, so a placement could not be compared with the simulation.
- **The placements are simulated again once the other models are unloaded.** They used to be simulated with those models still in memory, which made the GPU look fuller (and, with a vision projector, could push it off the GPU) compared with a normal simulation.
- **It also tries fewer layers on a GPU that uses its RAM** (70 % and 40 % of the VRAM the planner would use), up to 8 placements, because the largest GPU share is not always the fastest.

## [0.49.17] - 2026-12-15

### Added
- **`dllm chat`: chat with the loaded models from a terminal, also over SSH.** Interactive (`dllm chat`), one answer (`dllm chat "question"`) or from a pipe; streams the answer, shows tokens/s, keeps the conversation and has `/models`, `/model`, `/system`, `/new`, `/save` and `/quit` (Ctrl-C stops an answer). On the orchestrator's computer it needs no key; elsewhere `--url`, `--api-key` (or `DLLM_API_KEY`), `--insecure` for a self-signed HTTPS certificate. Stdlib only.

## [0.49.16] - 2026-12-15

### Fixed
- **The *Reset* of the learned VRAM margin did nothing** (its function had been lost in 0.49.8 while the node drawer was reorganised); it works again and asks for confirmation.
- Every reset button now asks for confirmation first: the node settings on the orchestrator, the recommended contribution (*Use recommended*) and a model's parameters (the calibration and network classification resets already did).

## [0.49.15] - 2026-12-15

### Changed (the learned VRAM margin shrinks by itself)
- After **3 successful loads that really used a GPU** (a good part of its memory) the margin learned for that node is reduced by one step (512 MiB), down to zero, so a margin learned from one failure does not stay forever. The reduction is **on trial**: if the next load runs out of memory again, the previous margin comes back and becomes a **floor** that is never reduced below again. A node event reports every reduction. *Reset* clears the margin and its history.

## [0.49.14] - 2026-12-15

### Changed
- The node card now says what the learned VRAM margin is: GPU memory kept free for its own work (the compute buffers and the CUDA / Vulkan context llama.cpp needs besides the model), learned after a load ran out of GPU memory; the layers that no longer fit go to the RAM.

## [0.49.13] - 2026-12-15

### Fixed
- **Text can be selected and copied anywhere in the panel again.** Periodic re-renders replaced the text under the mouse and dropped the selection; now an area whose text is selected is left alone until the selection is cleared (or a button is pressed), and then it is updated.

### Changed
- **Chat moved in the main menu** to sit between *System* and *About DLLM*.
- The node card explains in words why the cluster may see less VRAM than the node contributes (the learned safety margin), with a *Reset* button.

## [0.49.12] - 2026-12-15

### Added
- **Placement calibration.** *🎯 Calibrate placement* (next to *Simulate* and *Load* in *Run models*) tries the chosen model in several placements — the automatic one plus the best estimated combinations of nodes and GPU / RAM / CPU, up to 6 — loading, measuring the real decoding speed and unloading each one, and then shows estimated against real speed with the fastest highlighted and a *Load* button on every row. It warns first how it works, that it takes several minutes, that it uses the GPUs, RAM, CPU and network of the nodes and which models will be unloaded; those models are loaded again, as they were, at the end. It can be cancelled, and every measurement also teaches the automatic split. `POST /api/calibration/run` (`confirm: true` to start; without it, a preview) and `/api/calibration/cancel`.
- **Chat in its own window.** *⧉ Pop out* in the test chat moves the conversation to a separate window that keeps working if the main page is reloaded. Conversations are also kept across reloads (images and audio are not saved).

### Changed
- **Network classification (T0–T3) moved to System**, with *Measure the network* as a quick test inside it (the per-node button stays on every node).
- **«Delete the cluster and clean everything» is no longer offered when there is no cluster** (it was shown under *Advanced and dangerous options* even with high availability off).

## [0.49.11] - 2026-12-15

### Changed (Run models laid out like the node settings)
- **«Load or simulate a model»** now has titled groups with one setting per row (*Model*: model, context, target, pin; *Where to run*), then Simulate / Load, and the templates folded below.
- **«Models in memory»** keeps the table up front; its options are grouped in the folded «Placement and restore options» (*Restore*, *Redistribution*, *Estimate*) with an explanation under each.

## [0.49.10] - 2026-12-15

### Changed
- Removed the explanatory line next to the *Run models* / *Model library* buttons.

## [0.49.9] - 2026-12-15

### Changed (Models and Users tabs reorganised)
- **Models is split in two parts:** *▶ Run models* (cluster resources, load or simulate, models in memory — the placement and restore options are now folded in a «Placement and restore options» section) and *📦 Model library* (installed models with parameters, verify and delete, add models from Hugging Face / Ollama / another DLLM, downloads). Every installed model has a new **▶ Load…** button that jumps to *Run models* with it selected. The chosen part is remembered.
- **Users is split in five parts:** *Users*, *Groups*, *Roles*, *API keys* and *Sign-in lockout*, one at a time instead of a long page.
- Spanish leftovers in the model list («capas», «Cuant.», «Verificar», «aleatoria») are now English.

## [0.49.8] - 2026-12-15

### Changed (node settings panel tidied up)
- **The node's «Configure» drawer is now organised into titled groups with one setting per row** (name and explanation on the left, control on the right) instead of a loose grid where long texts pushed other options around: *Role in the cluster*, *Memory and speed*, *Integrated GPU* (only when it applies), *This computer*, and the *On the node* limits (device and the GPU / RAM / CPU sliders, each showing percentage and real amount). Advanced options keep hiding as before.
- Fixed a duplicated element id that made the node limits block hide the wrong control in manual mode.
- Spanish leftover «estimado» in the bandwidth field is now «estimated».

## [0.49.7] - 2026-12-15

### Changed (node resource manager)
- **GPU, RAM and CPU are now independent controls.** The single «Share of the computer» slider is replaced by three: *GPU memory to lend* (dedicated GPUs only), *RAM to lend* (on a GPU node, the RAM used together with the GPU for what does not fit in its VRAM) and *CPU threads to lend*, each with the real amount shown (e.g. «24 GiB of 32 GiB», «6 of 8 threads»). 100 % of the GPU with 50 % of RAM and CPU is now possible. New fields `gpu_share`, `ram_share`, `cpu_share` (agent `--gpu-share/--ram-share/--cpu-share`); the old `share` still works and applies to all three.
- **Better defaults:** the whole GPU (minus the safety margin) instead of 95 %, 75 % of RAM and 75 % of the CPU threads (8 cores → 6) instead of half. The node reports `ram_cap_bytes`, which the planner uses as the upper bound of the RAM it lends next to the GPU.
- **The node card now explains why the cluster may see less than the node contributes.** When DLLM ran out of VRAM loading a model it learns an extra safety margin for that node (512 MiB steps, up to 3 GiB) that is silently subtracted from the cluster's VRAM: the card shows «Usable by the cluster: 2.5 GiB (−1.0 GiB learned safety margin)» with a *Reset* link. The «CPU cores» tile of the cluster resources is now «CPU threads» (contributed, with the machines' total).
- Fixed Spanish leftovers («y … hilos») in the node panel messages.

## [0.49.6] - 2026-12-15

### Changed (measuring without a small model installed)
- **«Measure CPU and GPU» proposes the model it needs.** When no small model is installed, instead of failing with «a small model is needed» the panel asks: download **Qwen2.5-0.5B-Instruct (Q4_K_M)** (≈0.46 GiB, from Hugging Face) and measure with it, or cancel and leave everything as it is. It is always the same model, so the figures of every node are comparable; when it is installed it is the one used even if there are other small models. The download and the measurement run in one go (phase «downloading … %»), and a failed download is reported. `POST /api/node/devbench` answers `409 {needs_model}` and accepts `{"download": true}`.

## [0.49.5] - 2026-12-15

### Changed (measure with models loaded; CPU-load option explained)
- **«Measure CPU and GPU» no longer just fails when the node has models loaded.** The button asks first: *OK* = DLLM unloads the models of that node, measures (a few minutes) and **reloads them as they were**; *Cancel* leaves everything as it is. The orchestrator keeps its saved list of loaded models while measuring, so a restart in the middle brings them back. `POST /api/node/devbench` takes `{"free": true}` for this (without it, the old error remains).
- The node option **«Take the CPU load into account…»** is now «Count only the free part of the CPU (automatic mode)» with a visible explanation: if other programs use the computer's CPU, DLLM discounts that share when estimating its speed, so the integrated GPU may win; off by default.
- The measurement phase text «uno a uno» (Spanish left over) is now «one by one».

## [0.49.4] - 2026-12-15

### Changed (Connect tab organised)
- **Connect now has two parts, settings first**: *⚙️ Settings* (**API key for apps** and **Ollama-compatible API**, whose port is no longer hidden in advanced mode under the snippets) and *🔌 How to connect your apps*, with the real data of this DLLM: base URL, key and connection test, the *How to set it up* snippets (AnythingLLM, Open WebUI, Ollama, curl, Python, Tools) and *Available models and what they can do*.
- The key shown for apps is no longer the panel's own (administrator) key: when keys are not required it says «not required» and the snippets use `dllm` as a placeholder; when they are, it says `YOUR_USER_API_KEY` with a link to create one. `GET /api/access` reports `apps_key_required`.

## [0.49.3] - 2026-12-15

### Fixed (updates were not detected)
- **A development build now looks for updates on `main`.** The *Update DLLM* channel selector always started on «Release», so a build installed from `main` was compared with the last *published* release and said «you have the latest version» (and the «new version» badge also used Release). Now the channel defaults to the one of the running build (Dev → `main`, release → release), the choice is remembered, and the badge uses it. The `main` check is repeated after 10 minutes (it was 6 hours, so a version pushed after the last check did not show up for hours); releases keep 6 hours; *Check for updates* always looks again.

## [0.49.2] - 2026-12-15

### Changed (API key for apps: open by default)
- **Apps connect without an API key by default**; the option is now the opposite and easy to find: *Connect → API key for apps → Require an API key to connect to DLLM*. When ticked, chat and the models (`/v1`, Ollama API) need the key of a user (own permissions, rate limit and audit); the panel and the administration always did. This replaces the *Access to the models without an API key* section (trusted-networks list and «any network» box); `POST /api/users/open-inference` takes `{"require_key": bool}` (old `any` still works). An installation that had configured the old list keeps its behaviour. **Security note**: with the default, anyone who reaches an exposed orchestrator can use the models.

### Fixed (load failures show their cause)
- When `llama-server` dies while loading, the error is now the **real cause in one sentence** (e.g. «not enough memory while loading (… cudaMalloc failed: out of memory). The context (8128) may be too large for the free memory: try a smaller context, or let part of the model go to RAM») instead of the last six lines of its output, which on a crash are the stack trace (`…libllama-server-impl.so(+0x11f3fe) […]`). Stack frames are never used as the message; the full output stays in *Logs → last failure*.

### Added (vision projector in the Monitor)
- **The Monitor shows the memory of the vision projector** on the node that holds it: a line «👁 Vision projector: 1.9 GiB of VRAM · model» under the VRAM meter (or under the RAM one when it runs on the orchestrator CPU), and a «👁 Vision 1.9 GiB» part in the model chip, so the VRAM that the layers cannot use is accounted for. The node API (`models`) carries these parts with `"vision": true`.

## [0.49.1] - 2026-12-15

### Added (HTTPS from the panel)
- **System → HTTPS: set it up from the panel, no restart, with a safety net.** Three ways to get a certificate: **generate** a self-signed one (with `openssl`), **create a private CA** and a certificate signed by it (download the CA once and install it in your browsers: no more warnings), or **upload your own** certificate, key and optional chain/CA in PEM. It is applied in **trial mode** for N seconds (default 90): plain HTTP keeps working from the network during the trial, the panel waits until a browser completes a real TLS connection, and the certificate is kept only if you press *Keep HTTPS*; if nobody confirms in time (or you press *Roll back now*) DLLM goes back to how it was **by itself**, and nothing is saved to the configuration until it is kept. The certificate is swapped in the running server (panel, API and Ollama-compatible API), and can be disabled from the panel too. New `GET/POST /api/tls*` routes (permission `system`) and `dllm/tls.py::TLSManager`.

### Added (ports and network address in the installer)
- **Choose the ports before starting.** The wizard (terminal and web) checks the panel/API (8080), agent (8765) and RPC (50051) ports: a default that another program already uses moves to the next free one (and says so); a port chosen by the administrator that is busy is refused with a clear message. The terminal asks «Change the ports?» (default yes when one was busy); the web wizard has a *Ports* row under Advanced options with the suggested values. Reinstalling keeps the ports of the installation that is already there.
- **The LAN address is announced.** At the end of the install (terminal and web) and in the logs when an orchestrator or an agent starts: `http://LAN_IP:PORT` of the panel/API (or a note that it is only reachable from this computer and how to open it to the network) and `LAN_IP:PORT` of the node agent.

### Changed (vision projector in the plan)
- **The vision projector is now clear in the placement plan**: its memory is drawn as its own **hatched grey segment** in the bar (labelled «👁 Vision 1.9 GiB»), has its own row in the table, and a note explains that it reserves that memory of the node's GPU and **that is why the model's layers do not use all the VRAM**. If it runs on the orchestrator CPU it is shown too. The bar percentages are now of the total memory (layers + projector).

### Changed (panel layout)
- **New navigation**: *Monitor · Chat · Manage · Cluster · Notifications · Logs · System · About DLLM*. **Manage** groups *Nodes, Models, Users, Connect* and *Backup* as sub-tabs (the last one used is remembered). **Cluster** holds high availability (and the strict clock); **Notifications** the alerts (webhooks); **About DLLM** the version, *Update DLLM* and the license; *System* keeps HTTPS. The «new version» badge now points to *About DLLM*.
- **The panel no longer fights the user**: periodic refreshes (the high-availability card every 6 s, node and model lists every 2 s) used to collapse the `<details>` the user had opened (*Advanced and dangerous options*…) and clear what was being typed, so deleting a cluster was impossible. Re-rendering now keeps open sections, typed values and focus, and the high-availability card is not refreshed while a field in it has the focus.
- The confirmation word for deleting a cluster without a name is now `DELETE` (it was the Spanish `ELIMINAR` in an English panel); the webhook name placeholder is English.

### Added (change how DLLM starts, without reinstalling)
- **`dllm autostart [on|off|status]`** on the node itself (Linux: enables/disables the system service, with `sudo`; Windows: enables/disables the startup task and, to turn it on, asks for administrator permission once). The configuration is not touched.
- **From the orchestrator**: *Nodes → node settings → Start with the node's computer* (and the node card shows whether it starts with the computer, only at login, or not at all). It works when the node's agent can elevate (Linux with `sudo` without password, Windows agent with rights); otherwise the answer says to run `dllm autostart on|off` on that computer.
- **From the installer again**: reinstalling or reconfiguring keeps the current state (if you turned it off it stays off; the checkbox is under Advanced options).
- **Windows**: if the administrator permission is refused, the installer says clearly that DLLM will only start when that user logs on, and how to fix it later.

### Changed (start with the computer)
- **DLLM starts with the computer, not at login, and it is always a system service on Linux**: installed as root or by an administrator with `sudo`, the installer writes `/etc/systemd/system/dllm.service` (it runs as the user who installs, or as root when root installs), removes an older user service and enables it at boot: nobody has to log in. `dllm stop/open` and the uninstaller use `sudo` for it. Without administrator rights it falls back to a user service and says that it only starts at login (`sudo loginctl enable-linger USER` fixes it). On Windows the startup task needs administrator: if the installer is not elevated, Windows asks once (UAC) instead of silently falling back to starting at logon.
- The installer no longer asks «Start automatically at login?» (only under advanced options, as «Start with the computer»). The result says whether it starts with the computer or only when a user logs in, and how to fix it.
- The user service no longer sets `NoNewPrivileges` (it would block the `sudo` helpers of the firewall and the fixed IP); a service that runs as a normal user keeps working with them.

### Fixed (installing as root)
- **Installing as root no longer leaves DLLM without autostart.** In a root shell (`su -`, Proxmox console) there is usually no user bus and `systemctl --user` failed with «Failed to connect to bus: Operation not permitted». Now, as root, the installer writes a **system service** (`/etc/systemd/system/dllm.service`, `WantedBy=multi-user.target`, starts at boot), and `dllm stop/open` and the uninstaller use it; for other users `XDG_RUNTIME_DIR` is filled in when `su`/`sudo -u` lacks it.

### Changed (English only; Spanish as a downloadable translation)
- **Everything in the repository is now in English**: code, comments, messages, panel, tests, documentation, `CHANGELOG` and `NOTICE`. The Spanish documentation (`docs/es/`, `README.es.md`, `LEEME-INSTALAR.md`) is removed.
- **Spanish is a translation file, not part of the package**: `translations/es.json` is downloaded from the project repository the first time Spanish is chosen (the panel, installer and uninstaller selector, `dllm lang es`, `dllm --lang es …`, the wizard's language question) after asking the user, stored in `<config>/i18n/`, and refreshed after every update. Offline: `dllm lang es --import FILE`. Anything without a translation is shown in English. Removed the `en.json`/`en.tpl.json`/`en.re.json` dictionaries and `scripts/i18n_extract.py`.
- State values of the API that were Spanish words are now English (`free`/`paired`/`other`/`in_cluster`, `added`/`claiming`, `downloading`/`completed`/`waiting`/`joined`…). Nodes older than 0.49.0 are still recognised when they answer «already paired» in Spanish.
- `scripts/instalar-ubuntu.sh` is now `scripts/install-ubuntu.sh`; the CHANGELOG uses the English Keep a Changelog headings.

### Added (autonomous cluster clock)
- **The cluster no longer depends on synchronized clocks** (`dllm/clock.py`). Signatures carry the receiver's time: the sender learns the other machine's offset from the first authenticated `401` (an `X-DLLM-Time` header signed with the cluster secret; absurd offsets and changes under 2 s are ignored) and retries once. This applies to orchestrator↔node, orchestrator↔orchestrator, model copy and standby forwarding; discovery beacons no longer require a time window (they are still signed). The dashboard reports the offset for information only (NTP is still advisable for logs and certificates). Optional **strict clock** (off by default; checkbox in System → High availability): no compensation and a ±60 s window for beacons too; requires NTP or internet. Tests: `tests/test_clock.py` and `tests/test_clock_e2e.py` (real processes with clocks skewed by ±hours, failover included).

## [0.49.0] - 2026-12-12

### Added
- **High availability (HA): several orchestrators in the same cluster, one in charge and the others waiting** (`dllm/ha.py`, `dllm ha init|join|status|stepdown|promote|leave`). The nodes are the arbiter: each one grants its **lease** (`POST /lease`) to a single orchestrator at a time and only obeys that one (they require the `X-DLLM-Holder` header; reading, `/info`, stays open to everyone in the group). The active one renews it every 3 s; standby orchestrators copy its configuration (users, keys, settings, templates, model list and `loaded.json`, which is now also included in backups) and watch it; if the active one goes down, the one with the highest priority acquires **all** the leases (or none) after `failover_s` + 5 s per rank, applies the copy and restarts as active, restoring the models. An active orchestrator that sees another one already holding all its nodes steps aside by itself (fencing). The active one gives the nodes the group list (`POST /ha/peers`): they accept its IPs and announce themselves to all of them, so a replacement with a different IP works without touching the nodes. Orderly shutdown (`dllm ha stepdown` or stopping the service): releases the nodes and notifies the next one. Messages between orchestrators are signed with the cluster secret (`/api/ha/peer/*`). Unit tests (`tests/test_ha.py`) and end-to-end tests with real processes (`tests/test_ha_e2e.py`): startup, standby and copy, sudden death of the active one, return as standby, and orderly handover. Pending: syncing the model files, an intermediate server that forwards to the active one, and the dashboard.

### Added (high availability wizard)
- **«High availability» card in the dashboard (System)**: enable, **invite** (single-use `dllmha.…` code valid for 15 min), **join** from the second orchestrator's dashboard, live member table (active / standby / not responding, priority, address, version, whether it already has a copy), change priority, **hand over control** to a specific member or to the next one, **remove** and **disable**. «Protected / no standby» warning. In the CLI: `dllm ha invite` and `dllm ha join CODE`.
- Secure invitation: the code's secret never travels (HMAC proof, and the configuration copy is encrypted with a derived key); limit of 5 failed attempts in 5 min; it expires and is consumed.
- The standby orchestrator serves a **status page** (who is in charge, with a link) at its address, instead of an error.
- API: `GET /api/ha/status` (with live members), `POST /api/ha/enable|invite|accept|priority|stepdown|remove|disable` and `POST /api/ha/peer/leave`.

### Fixed / improved (found in the real test battery with Windows and Linux)
- When joining a group (and when taking over), **the machine's own settings are not overwritten**: its node agent (device, memory, threads), ports, folders and llama.cpp. Previously a Linux orchestrator inherited `device: Vulkan1` from a Windows one.
- An old `--secret` on the command line no longer prevents an orchestrator that has joined from using the group secret.
- An orchestrator that **leaves** the group (or is removed) keeps a new secret of its own: with the group's secret it would have adopted the nodes and fought with the active one.
- A machine that is both orchestrator **and** node (role *both*) commands its local agent even if, as a node, it is leased to another orchestrator.
- The HA identity uses the orchestrator's real beacon port (previously a fixed 50999 if it was not the default: the nodes did not announce themselves to the standby).
- Disabling HA waits to see the nodes after a recent start and is no longer undone by a renewal cycle in progress; the dashboard suggests the URL with the real port.
- **The node firewall widens itself** on receiving the orchestrator list (Windows `DLLM` rule with `netsh … set rule … remoteip`, Linux helper): in DSH the rule only let vW's IP through, and a standby with another IP could not even connect. When the group is dissolved, nodes **forget** the IPs of the orchestrators that leave (allowed and announcements).
- **Stopping the service (`SIGTERM`) now does hand over control**: the `CLOSING` condition in the `finally` prevented it; previously the standby took as long as for a crash.
- **Priority respected on failover**: if the failed active one's lease had not yet expired, the preferred standby waited another full period and a lower-priority one overtook it (seen when shutting down Windows in the real battery). Now it retries on the next cycle (which also brings failover down to ~22 s).
- A standby that takes over **remembers the active one's nodes** as added by IP (a failover right after joining did not find them because no beacon had reached it yet).
- Tests: 13 new unit tests (`tests/test_ha_join.py`), a wizard E2E with real processes (`tests/test_ha_wizard_e2e.py`) and the real lab battery (Windows ↔ Linux, 1 to 3 orchestrators; results in USO/USAGE).

### Added (cluster ID, versioned list, dissolve and reset)
- **The cluster needs at least 2 orchestrators from its creation**: «Create cluster» (dashboard and `dllm ha init --cluster`) leaves it *pending* with an invitation code; HA only starts when the second one joins. The primary first checks that the second is a **reachable, free DLLM orchestrator** (`GET /api/ha/probe`, public), and the new orchestrator **confirms** the join when finished (`/api/ha/peer/joined`): if it fails halfway, no ghost member is left behind.
- **Cluster ID** (truncated `HMAC(secret)`, public) and **versioned member list** (generation): nodes store it, only accept an equal or newer generation (`409` if older), expose it in `/info` (`cluster_id`, `ha_gen`), and the dashboard warns about those that do not know it yet. The list accepts **host names** (resolved and refreshed) as well as IPs.
- **Dissolve the cluster**, choosing which orchestrator keeps the nodes (if it is another one, control is handed to it and it dissolves on taking over), confirmation by typing the name, and a **tombstone** for powered-off nodes (they are notified when they return; an administrator can dismiss it manually, with a warning while any remain pending). When only one orchestrator is left, the cluster dissolves itself.
- **Delete the cluster and clean everything up**: nodes unpaired (`POST /release`) and orchestrator left with no cluster, nodes or loaded models, with a new secret of its own; keeps users, keys, models and settings; prior backup and double confirmation (name + administrator password); powered-off nodes pending with the old secret only to release them.
- **Release node** (button in Nodes, `POST /api/node/release`): the node is left unpaired and another orchestrator can claim it.
- New module `dllm/ha_admin.py`; tests `tests/test_ha_cluster.py` (17) and the extended wizard E2E (create pending → join → generation on the nodes → handover → remove and automatic dissolution → dissolve with a powered-off node and tombstone → reset).

- **Per-member maintenance mode**: a standby in maintenance keeps copying the configuration but does not take control (neither on active failure, nor on request, nor starting by itself) and does not count in the priority staggering; on the active one, «Put this one in maintenance» first hands control to the next available standby. Switch in the table, `dllm ha maintenance on|off`, `POST /api/ha/maintenance`; the flag travels in the versioned member list.

### Added (model copy and standby forwarding)
- **Standbys copy the active one's model files by themselves** (`dllm/ha_models.py`): by default the loaded and pinned ones (with the parts of split models and the `mmproj`), or all of them, or none (selector «Copy models to standbys» in the dashboard, `POST /api/ha/settings`). Same relative name, resumable (Range), with free-space and path checks (never outside its folder), requests signed with the cluster secret; the member table shows `models n/m` and the progress. This way the standby that takes over can restore what was loaded.
- **A standby serves any request by forwarding it to the active one** (`dllm/ha_proxy.py`): dashboard, OpenAI/Ollama API and streaming chat (SSE) through any orchestrator's address. The active one still authenticates and receives the client's real IP in a header signed with the cluster secret (it only accepts it from a group member); no loops between standbys; with no active one (the seconds of a failover) it answers `503`. The standby's status page moves to `/ha-status`.
- Nodes older than 0.49.0 are not supported in a cluster: update them by hand (the dashboard warns about them).
- Tests: `tests/test_ha_proxy_models.py` (9) and `tests/test_ha_models_e2e.py` (5, with different model folders: copy, dashboard and streaming chat forwarding, restoring the copied model when the active one goes down).

### Added (cluster fixed IP)
- **Floating IP**: the cluster has a fixed IP (`ha.vip`, new in the versioned list: all members know it) that **only the orchestrator in charge puts on its network card** and announces with a gratuitous ARP; it releases it on handover, in maintenance, on stopping the service, on stepping aside due to fencing or on going blind, and on dissolving or cleaning up the cluster. A standby never has it (if one left over from a previous active is set, it removes it). Before setting it, it checks that nobody answers on it.
- **Chosen by the user or by DLLM**: when the cluster is created, a free IP in the subnet (`.254`, `.253`…) is assigned automatically if none is entered; it can be changed by hand, re-picked as a free one, or removed (`POST /api/ha/vip`, `dllm ha vip`, «Cluster fixed address» card with a copy button). It validates that it is in the same subnet and not used by an orchestrator or a node.
- **Permissions**: Windows `New-NetIPAddress -SkipAsSource` (the task is already administrator); Linux, a helper (`dllm/vip_helper.sh`, `/usr/local/libexec/dllm-vip`) with a restricted sudo rule, which validates IP, prefix and interface; installed by an orchestrator's installer or by `dllm vip setup`; `dllm vip status`.
- Dashboard warning when **the active one reaches none of its nodes** («another standby will take over in a few seconds»); while in this state it does not keep the fixed IP.
- The IP **expires by itself** (12 s) and the active one renews it every cycle: if its process dies while the machine is alive, it disappears without help (Linux `ip addr … valid_lft`, Windows `-ValidLifetime`). Fixed during the real test: the Linux helper computed the prefix wrongly when removing it.
- Tests: `tests/test_vip.py` (14) and the extended models E2E (the IP is set only by the active one on each failover, `DLLM_VIP_DRYRUN`).

### Added (clock checker and homelab guide)
- **Clock checker**: the dashboard warns when a member's or a node's clock differs by more than 20 s from the active one's (signatures stop being valid at 60 s); the member table carries the offset (`skew`), discounting the round trip.
- **Measured cost of a standby**: ~33 MiB of RAM and 0.02 % CPU (the active one ~60 MiB and 0.2 %); the configuration copy is a few KiB every 10 s.
- **«High availability in a homelab» guide** (`docs/HA-HOMELAB.md` and `docs/es/HA-HOMELAB.md`): how many orchestrators, shared model folder versus copying, fixed IP, five-step setup, maintenance without downtime, what to expect on a failure, and a checklist.

### Fixed (clocks)
- **Node leases and standby deadlines now use the monotonic clock**: a wall-clock jump (NTP at VM startup, time change) lengthened a valid lease by as much as the backward jump (a dead active one would have blocked failover for up to an hour) or shortened it on a forward jump. Signatures remain ±60 s (unavoidable); what happens if a clock drifts is documented.

### Fixed in the exploration battery with all machines
- **An active one that loses all its nodes but still answers was not taken over** (standbys only checked whether the active one responded): now the standby that does reach the nodes takes over after 30–40 s. The orchestrators' own agents («both» machines) do not count as nodes, and a cluster made up only of «both» machines is never considered blind.
- **A machine with two network cards (DSH: copper and fiber) was counted twice** (its GPU was split twice) and moved from one address to the other every minute: now a single entry, and it keeps the address it already had while that one responds; a standby's node copy does not duplicate it either.
- **Nodes older than 0.49 are reported separately** («not protected») instead of being mixed with «do not know the list yet».
- **Handover carries the current member list to the chosen standby**: previously the new active one could start with the one from a few seconds earlier (a member just taken out of maintenance ended up in maintenance again).
- A `401` between orchestrators suggests checking the clock (signatures are valid ±60 s).
- New checks in the real battery: users and keys created after joining are inherited, a network cut only between orchestrators (no split brain), active one isolated from its nodes, old node, real maintenance, and failovers with a model on the CUDA GPU.

### Fixed (found while testing)
- **A standby that left the group started again as active**: its watcher kept the old copy of the configuration and undid the departure.
- A copy restored on a machine **with no configuration of its own cloned the HA identity** (id, priority, members) of the source orchestrator; it is now never inherited.
- **A released node opens its firewall to the local network again** (previously it only let the previous orchestrator through and another one could not claim it: seen with the Windows node in the real battery).
- **Backups no longer fail because of corrupt auxiliary state**: after a VM was powered off abruptly, `loaded.json` and `nodes_added.json` turned up filled with zeros (NTFS) and a member's join failed with «not valid JSON»; they are now normalized (BOM/UTF-16) or skipped, and `loaded.json`/`nodes_added.json` are written with `fsync`.
- The copy the new member receives always carries the **secret in use** (previously missing if the active one had been started with `--secret` without having it in `config.json`), and an old `--secret` no longer overrides the one in the configuration after joining, leaving or cleaning up.

## [0.48.43] - 2026-12-12

### Documentation
- New section «If the orchestrator dies or has to be replaced» (USO/USAGE) with the five ways to make the nodes obey a replacement orchestrator (handover, same IP, re-pointing with the join code, claiming them again, and `--no-restrict-ip`), each tested on a real cluster with figures. The backup carries the secret but not the IP, and each node only accepts its orchestrator's IP.

## [0.48.42] - 2026-12-12

### Fixed
- **CUDA was not detected with the new NVIDIA drivers**: `nvidia-smi` now prints «CUDA UMD Version: 13.5» (next to «KMD Version») instead of «CUDA Version: 12.x»; the installer did not recognize it and chose Vulkan instead of CUDA (seen when re-running the wizard on vAI1, an RTX 3060). `installer.parse_cuda_version` understands both formats. Tests in `tests/test_syslibs.py`.

### Added
- `dllm setup --no-restrict-ip` (node role): the node accepts connections from any IP that knows the secret, not just its orchestrator's. A replacement orchestrator restored from a backup (same secret) with a different IP can control it without reconfiguring it, by adding it by IP. It is less strict: use it if you prefer being able to replace the orchestrator in exchange for accepting any IP on your trusted network.

## [0.48.41] - 2026-12-12

### Added
- **Handover of nodes to another orchestrator** (`dllm handover NEW_IP`, `POST /api/nodes/handover {"orch_ip":…, "keep_old":…}`, `nodes` permission). Each node only accepts the IP of the orchestrator it was paired with and announces itself to that IP; that is why a new orchestrator restored from a backup (same secret) could **not** control the previous one's nodes. Now, with the old orchestrator still alive, its backup is restored on the new one, the handover is run, and all the remote nodes start obeying and announcing themselves to the new one (the agents on the orchestrator's own machine do not move with it). The node saves it in its configuration and it persists after a restart; with `--keep-old` it keeps accepting the previous one too. Tests in `tests/test_nodeuid.py`.

## [0.48.40] - 2026-12-12

### Fixed
- **Node identifier (0.48.32): two nodes with the same `uid` were confused and the orchestrator kept changing their address endlessly.** It happened with agents on the same machine sharing a folder (the full end-to-end suite, which had not been run again with that code, exposed it) and would happen with **cloned machines** (a VM copied with its `~/.dllm`). Now: (1) each agent stores its `uid` per port (`node_uid_PORT`, 8765 stays as `node_uid`); (2) an already registered address is never moved; (3) a new address is only taken as «the same node that changed IP» if the same **process** responds (the agent reports its start time, `started`) or if the previous one is down; if both respond and they are different processes, they are treated as two nodes and a possible clone is reported; (4) a node does not change address more than once per minute. Tests in `tests/test_nodeuid.py`.

## [0.48.39] - 2026-12-12

### Documentation
- New section «Multiple orchestrators» (USO/USAGE) with what can and cannot be done between two DLLM orchestrators, tested in 0.48.38 with two real clusters (vW + node with a CUDA GPU, and a Windows 11 + CPU node): they work in parallel without bothering each other, a 1.88 GiB model is copied from one to the other in ~20 s with the same SHA-256 fingerprint, both are managed from one terminal with `--url`, the backup clones the orchestrator's identity (and this can be undone), and a node always belongs to a single orchestrator. What is missing goes to the roadmap.

## [0.48.38] - 2026-12-12

### Fixed
- `dllm uninstall --purge` left behind the copy of the code that the one-command installer downloads (`~/dllm-src` or `%USERPROFILE%\dllm-src`, about 30 MB). It is now deleted too, only if it really is a DLLM folder (with `scripts/build_package.py` and `dllm/__init__.py`). Tested on Windows 11: the uninstall removes the startup task, the firewall rules, the shortcuts, the processes and the folders, and closes the ports.

## [0.48.37] - 2026-12-11

### Fixed
- Windows trusted roots (0.48.35 and 0.48.36): waiting did not work, because a running process **never sees** the roots that Windows adds afterwards (each process keeps a copy of the store; verified: 40 s without seeing them on a clean Windows 11, while a new process did see them). Now, after asking Windows for the root, DLLM reads the trusted roots from a new process (PowerShell) and adds them to that process's TLS context (`util.refresh_windows_roots`), and the installation wizard requests them in advance (Hugging Face and the Ollama registry) so that the service, which starts later, sees them from the first moment.

## [0.48.36] - 2026-12-11

### Fixed
- The fix for Windows trusted roots (0.48.35) retried too early: Windows adds the root asynchronously, a few seconds after the request that triggers it, and the connection kept failing. Now it retries with short waits (up to ≈15 s). Verified on the VM: Ollama's root showed up a few minutes later without doing anything.

## [0.48.35] - 2026-12-11

### Fixed
- **Model downloads on a freshly installed Windows** (tested on a clean Windows 11 26H2 with the «both» role): Python gave `CERTIFICATE_VERIFY_FAILED` against Hugging Face and the Ollama registry, even though GitHub worked fine. Windows ships few trusted roots and downloads the rest when a system application needs them; Python only sees those already present. Now, if a connection fails because of a certificate on Windows, DLLM asks Windows (PowerShell/Schannel) to add that server's root and retries once (`util.urlopen_roots`, used in model, llama.cpp and update downloads). Tests in `tests/test_syslibs.py`.

## [0.48.34] - 2026-12-11

### Fixed
- **Windows installer on a freshly installed Windows** (tested on a clean Windows 11 26H2): `winget` exists but does not work (its sources are uninitialized: `0x8a15000f`), and the installer took it as good —for both Python and the Visual C++ Redistributable— and ended up saying «Python was installed but is not visible yet» without having installed it. Now it uses only the `winget` source (the `msstore` one asks to accept terms), checks the exit code and, if it fails, downloads the official installer directly (python.org and aka.ms, with signature verification). Test in `tests/test_scripts.py`.

## [0.48.33] - 2026-12-10

### Fixed
- Linux installer: if `loginctl enable-linger` cannot be done without permissions (polkit), it is retried with `sudo` (recent credential or terminal), so that a server's node keeps running when the last session closes instead of merely warning. Previously the warning was all that was left.
- The wizard showed «Firewall:» with no text when none was active; it now says nothing needs to be opened.
- Documentation: installation on machines without `curl` (`bash <(wget -qO- …/install.sh)`).
- Tested on a freshly created Ubuntu 26.04 LXC container (without `curl` or `git`) with the UHD 630 iGPU of an i5-8600: the requirements checker installed `libgomp1`, `libvulkan1` and `mesa-vulkan-drivers`, gave the user permissions on the GPU, and the node joined the cluster seeing the iGPU.

## [0.48.32] - 2026-12-10

### Added
- **The node is recognized by its own identifier, not by its IP.** Each agent creates a stable `uid` at startup (`~/.dllm/node_uid`, 600) and announces it in its signed beacons and in `/info`. If a node changes address (cable ↔ Wi-Fi, DHCP, another card), the orchestrator **does not create a duplicate node**: it checks that the same `uid` answers at the new address and changes its address, keeping its id (settings, reservations and allocation remain valid) and re-measuring the link. If the node is serving a model, it is not touched live: it is moved when it finishes or if its previous address stops responding. Adding by IP a machine that is already present with another address returns the same node. Earlier agents (without `uid`) work as always. Tests in `tests/test_nodeuid.py`.
- If the machine has Ethernet and Wi-Fi, the node announces itself through the default route's interface: give the cable a lower metric than the Wi-Fi (Linux: `metric: 100` in the netplan route; Windows: `Set-NetIPInterface -InterfaceAlias "Ethernet" -InterfaceMetric 10`) so that it wins when connected.
- **System requirements on Windows too** (`installer.preflight`): GitHub access, disk space and, with Vulkan, the GPU driver's `vulkan-1.dll` loader; on Linux also the libraries, the Mesa driver and GPU permission (0.48.30). Tests that run on both systems.

## [0.48.31] - 2026-12-10

### Fixed
- `install.sh` with `curl … | bash` in a terminal hung: the `exec </dev/tty` line (so the wizard has keyboard input) made bash read the rest of the script from the terminal. Now the whole flow is inside a `main` function called at the end, so the entire script is read first. (`bash <(curl …)`, the documented form, was not affected.) Tests with a real terminal (`pty`) in `tests/test_scripts.py`.

## [0.48.30] - 2026-12-10

### Added
- **The Linux installer measures the system requirements and fixes what it can** (`installer.linux_preflight`), before downloading llama.cpp: GitHub access, disk space (≥ 3 GiB), `libgomp` and the Vulkan loader, the **Mesa Vulkan driver** for the Intel or AMD GPU (`mesa-vulkan-drivers` and equivalents) and **permission on `/dev/dri`** (if the user is not in the `render` group, Vulkan does not see the GPU and the node stayed on CPU without explaining why: it is added to `render` and `video` and its user service is restarted). It installs with `apt`, `dnf`, `yum`, `pacman`, `zypper` or `apk`, as root, with passwordless `sudo`, or with `sudo` if there is a terminal; if it cannot, it gives the exact command. Measured on a freshly installed Ubuntu Server 26.04 on the Latitude 5330. Tests in `tests/test_syslibs.py`.

## [0.48.29] - 2026-12-10

### Fixed
- Linux installer: on a minimal server (freshly installed Ubuntu Server) `rpc-server` did not start for lack of `libgomp1` and the installer only said so. Now it installs `libgomp` (or the Vulkan loader, if missing) with the system package manager —as root, with passwordless `sudo`, or with `sudo` if there is a terminal— and retries; if it cannot, it explains what to install. Tests in `tests/test_syslibs.py`.

## [0.48.28] - 2026-12-10

### Fixed
- Installer: `--yes --role node` without `--join` still asked for the join code (and the orchestrator's IP) and crashed with `EOFError` where there is no keyboard (SSH, scripts). With `--yes` it no longer asks: the node waits for the orchestrator to claim it from its dashboard.

## [0.48.27] - 2026-12-10

### Fixed
- Tests: `test_targets` (tests 7, 11 and 11b) depended on the RAM bandwidth each machine measures and failed on machines with few cores (such as the GitHub runner); it now fixes that bandwidth and decides the same on any machine.

## [0.48.26] - 2026-12-10

### Fixed
- A request to a model that was still loading in another slot returned «model not ready (state READY)» with slot 0's state; it now reports the state of the requested slot.

### Documentation
- README and guides: the tested status is described by what has been verified (CUDA, AMD and Intel Vulkan, integrated GPUs, hybrid CPUs, Windows installer, OpenAI/Responses/Ollama APIs, embeddings…) and what is pending is left only in the roadmap.

## [0.48.25] - 2026-12-10

### Added
- **Non-release versions are identified as «Dev»**: the dashboard (node cards and list, footer and update selector; not the header, which is for models and their status), `dllm --version`, the orchestrator and agent startup log, and `channel` in `/api/state` and in each node's `/info`. Only the package built by the release workflow (`DLLM_RELEASE=1` writes `dllm/_channel.py`) does not carry the label. Tests in `tests/test_channel.py`.
- **Update selector**: *System → Update DLLM* distinguishes «Release: published version (recommended)» from «Dev: main branch (unpublished, may have bugs)», and the check result and the notice badge carry the label «release» or «🧪 Dev».

## [0.48.24] - 2026-12-10

### Added
- **Hybrid CPU: performance and efficiency cores** (`dllm/cpucores.py`, per-node setting `cpu_cores`: `all` by default, `perf`, `eff`; `--cpu-cores` in the agent; `/cpu-cores` API): the node card shows «Hybrid CPU: 2 performance + 8 efficiency» and *Nodes → Configure → CPU cores* limits the
  `rpc-server` to one group (threads and process affinity) from the next model load. Detection on Windows (CPU sets, `GetSystemCpuSetInformation`) and Linux (Intel's `cpu_core`/`cpu_atom` and ARM's `cpu_capacity`). Tested on the Latitude 5330 (detects 2 + 8 and applies the exact masks, 0xF and 0xFF0).
- **Measured on that i5-1245U** (llama3.2 3B Q4_K_M, CPU only): all threads is fastest (184 tok/s reading, 17.5 generating); the 10 of DLLM 183 / 17.1; performance only 165 / 14.4; efficiency only 136 / 15.6. That is why **the default remains «all»** and the setting is for those who want to leave a group free.

## [0.48.23] - 2026-12-10

### Changed
- **The monitor no longer shows «VRAM» on integrated GPUs**: their memory is the machine's own RAM (which is already shown separately), so the node card's «VRAM» meter, the node summary, each model's «live» row, «free VRAM» when redistributing and the cluster total no longer
  count or name an iGPU's (the card explains it in one line). In the node list, the contributed memory says «of RAM (iGPU)». With a dedicated card everything stays the same.
- **Machines with both an iGPU and a dedicated card** (vW, hybrid laptops): the node's GPU list labels each memory as what it is, «VRAM» for the dedicated one and «Shared RAM» for the integrated one (`igpu` on each GPU in the telemetry), and the meter of each lent GPU likewise.

## [0.48.22] - 2026-12-10

### Changed
- **The dashboard no longer offers «GPU + RAM» (nor the «Also use its RAM when the model does not fit in its GPU» checkbox) on nodes with an integrated GPU or no GPU**: on an iGPU the graphics memory is the RAM itself, so choosing it made no difference and was confusing (allocation already treated it as «GPU»).

## [0.48.21] - 2026-12-10

### Fixed
- **The agent (and the orchestrator) did not start if the cluster secret began with «-»** (1 in 64 generated secrets): `dllm agent --secret -xxxx` was interpreted by argparse as another option («expected one argument») and the startup service failed.
  Seen as an intermittent `test_setup` failure. It is now passed as `--secret=VALUE`. Test with secrets starting with `-`, `_` and a letter.

## [0.48.20] - 2026-12-10

### Fixed
- **Probable cause of the Latitude's disappearances: «Modern Standby» (S0)**, which Windows activates when the screen turns off (5 min on AC power; 30 s on the lock screen) and which shuts down a USB network adapter even when there is a sleep
  lock (events «entering Modern Standby» at the exact time of each drop). `dllm power on` now also sets the screen-off timeout **on AC power** to «never», both normal and with the session locked (the latter is a hidden Windows setting), and restores it with `dllm power off`; on battery it is not touched. And the same with **closing the lid** (action «do nothing» on AC power), the other common trigger on a laptop used as a server.
- Hidden Windows settings (screen off with the session locked, closing the lid) are made visible (`powercfg /attributes`) so that their value can be read and restored; a backup made by an earlier version is completed with whatever is missing without touching what was already saved.

## [0.48.19] - 2026-12-10

### Fixed
- **USB network adapter that kept dropping (Dell Latitude 5330, Realtek Gaming USB 2.5GbE with Microsoft's generic 2015 driver)**: that driver lacks the vendor-specific settings (`*SelectiveSuspend`, Green Ethernet, EEE), so `dllm power on` did not
  reach where it mattered. It now also disables «Allow the computer to turn off this device» via WMI in the adapter's chain: the USB root hub and the board's USB controller (xHCI) (taking effect immediately, without restarting the adapter),
  and `dllm power off` leaves it as it was. Documented that the ideal is the manufacturer's driver (Realtek via Windows Update → Optional updates).

## [0.48.18] - 2026-12-09

### Fixed
- **Power settings on Windows: the agent does not run as administrator** (on purpose), so the network/USB part of 0.48.17 would almost never have been applied. That part is now applied by **the installer** if it is run with administrator/root permissions, or by the new
  **`dllm power on|off|status`** command from an administrator/root console; the agent still prevents suspension, respects what is already applied (does not repeat it or lose the original values) and,
  if it is disabled from the orchestrator without permissions, says so and keeps the backup so that `dllm power off` can undo it. Tests of that permission split.

## [0.48.17] - 2026-12-09

### Added
- **Node power settings** (`dllm/power.py`, `power_tweaks` setting, on by default): a laptop that suspends or a USB network adapter that the system puts to sleep were knocking a cluster node off at times (seen with a 2.5G USB adapter).
  While the agent is active DLLM **prevents system suspension** (Windows: power request, checked with `powercfg /requests`; Linux: `systemd-inhibit`, which needs a logged-in session or root and, if systemd refuses, says so with the fix)
  and, with administrator/root, **disables network/USB power saving** (Windows: adapters' selective suspend, «Green Ethernet / EEE», USB selective suspend and suspend on AC power; Linux: USB adapters' `power/control` and Wi-Fi power saving).
  The previous values are saved (`power_backup.json`) and when disabled everything returns to how it was. **The installer announces it** (terminal, web with checkbox and `--no-power-tweaks`), and **it can be disabled per node from the orchestrator**
  (*Nodes → Configure*, `power_tweaks` API); the agent reports in `/info` what was applied and what it could not. Tested on real Windows (DSH: apply/revert USB and power request) and real Linux (vAI1).
- Tests with simulated Windows and Linux (applies, undoes, without administrator, without permissions, does not duplicate).

## [0.48.16] - 2026-12-09

### Changed
- **The installer fixes missing dependencies on Windows instead of just warning** (seen on a freshly installed Latitude 5330, without `winget`): if the Visual C++ Redistributable is missing, the terminal and web wizards download Microsoft's official installer,
  **verify its Microsoft signature**, install it silently (with elevation if not administrator) and continue; the result appears as a «Dependencies» step. `install.ps1` does the same without `winget` and, if Python is missing, installs
  Python 3.12 from python.org (Python Software Foundation signature verified, for the current user only). If something fails it gives the exact command to do it by hand. Smart App Control still only warns (it cannot be fixed without touching the user's security).
- Tests with simulated download and execution (installs only what is missing, elevation without administrator, invalid download, error code, DLLs still missing).

## [0.48.15] - 2026-12-09

### Added
- **Warning before installing on Windows 11 with Smart App Control active or in evaluation**: it blocks llama.cpp's unsigned DLLs and the installation failed at the end
  (seen on a Latitude 5330). Now `install.ps1`, the terminal wizard and the web wizard warn **before downloading anything** (`VerifiedAndReputablePolicyState` is read from the registry), explain that
  disabling it is **irreversible** (Windows does not let you turn it back on except by reinstalling; Defender and SmartScreen stay active) and ask for confirmation (`--yes` / `DLLM_YES=1` skip it). The final error message also mentions it.
- Tests of the registry state, the text and the terminal wizard.
- **Warning (and fix) when the Visual C++ Redistributable is missing** (also seen on the Latitude 5330: «rpc-server does not start: a DLL is missing (0xc0000135)» with Vulkan and with CPU): a freshly installed Windows does not ship
  `vcruntime140`, `vcruntime140_1` or `msvcp140` in `System32` and llama.cpp does not start. `install.ps1` installs it with winget if missing; the terminal and web wizards warn **before** installing with the exact command
  (`winget install -e --id Microsoft.VCRedist.2015+.x64`); and error 0xc0000135 no longer just says «reinstall llama.cpp» but gives this probable cause.

## [0.48.14] - 2026-12-09

### Added
- **Take CPU load into account** (per-node setting `cpu_aware`, off by default; checkbox in *Configure* for a node with an integrated or old GPU): in automatic mode, it subtracts from the measured CPU the load that other programs put on it at that moment
  (only if the node is not already serving a model), so the integrated GPU can win even if it is less powerful. Without the checkbox, speed always rules; *Use the integrated GPU* remains the manual choice (now labelled «leaves the CPU free, even if slower»).

## [0.48.13] - 2026-12-09

### Added
- **Recovery from `ErrorDeviceLost`** (the GPU stops responding: Windows' TDR kills computations longer than ~2 s, typical of an iGPU or an old GPU with a long prompt; tested on vW with the UHD 630 and 2300 tokens).
  Previously all subsequent requests failed until reloaded by hand. Now DLLM detects it in llama-server's response, **reloads the model with small batches** (`-ub 64 -b 128`, unless the user sets their own)
  and **retries the request once** (if it fails again it answers `503` with an explanation).
- **Automatic allocation takes it into account**: the node is marked (`gpu_lost` in its settings) and until it is measured with small batches its **CPU** is used instead of that GPU; *Measure CPU and GPU* then measures that GPU with `-ub 64 -b 128`
  (the result carries `ub`) and decides with the real speed, slower at reading the prompt (UHD 630: ~13 tok/s versus ~33 for the CPU). The measurement notice explains it; *Use the GPU* in the node settings overrides it.
- Test with a simulated `llama-server` that loses the GPU once (reload, small batches and retry).

## [0.48.12] - 2026-12-09

### Changed
- **An old dedicated GPU falls back to the CPU if the measurement says so**: until now «use the CPU if the CPU/GPU measurement comes out worse» only applied to *integrated* GPUs. On vW (Quadro K600 + UHD 630 + i5-8600) the measurement with a small model
  gave K600 pp 23 / tg 18, UHD 630 pp 370 / tg 37 and CPU pp 512 / tg 69, and allocation kept using the K600. Now, once measured, the node is used as CPU (and the note says so); without measuring, an old dedicated GPU still lends its GPU
  (an old integrated one still goes to the CPU until measured). The card already offered «Use that GPU» for the fastest one (the UHD 630 in this case).
- The «GPU or CPU» decision uses the measurement of the device being lent **now** (`devices[<lent>]`), not that of «the GPU» there was when measuring: if the GPU is changed after measuring, the earlier one's measurement no longer decides.
- Tested on vW (orchestrator + node, i5-8600, Quadro K600 1 GB + UHD 630): the K600 cannot even load a 135M model (its 1 GB does not cover DLLM's margin); with the UHD 630 a 135M model gives ~46 tok/s (CPU ~66);
  a 3.3 GB model places itself on DSH.

## [0.48.11] - 2026-12-09

### Fixed
- **Release 0.48.10 failed at GitHub's test step**: `test_orphans` (new in 0.48.8) started real processes named `llama-server` and expected exactly one PID, but in the full single-process suite other tests leave simulated `llama-server`s hanging from the same process and the sweep (correctly) terminated those too. Now the test uses a fake `/proc`
  (no real processes or coreutils dependency), and detection of the DLLM folder also resolves symbolic links (the installation may be in one).
  The full suite passes with the same command as the workflow (495 tests).

## [0.48.10] - 2026-12-09

### Fixed
- **Embedding and reranking models are recognized automatically**: a GGUF with BERT architecture (nomic-embed-text, bge, jina…) is loaded as an embeddings model and one with «rank» pooling as a reranker,
  without having to mark it in Parameters (previously `/v1/embeddings` answered «does not support embeddings (supports: chat)» with a freshly downloaded `nomic-embed-text`). What the user saves in Parameters
  still takes precedence (also to turn it off). The model list includes `auto_settings`.

### Documentation
- Troubleshooting (EN/ES): *VRAM occupied with no model loaded*, *Windows node that stays on the old version after updating* and what GPU data is now available on Windows (Radeon with clocks, temperatures and fan).
- Architecture: GPU telemetry sources up to date (clocks, hot spot, ADL on Windows). README, roadmap and installation: ROCm measured on Windows (the official package needs the HIP SDK). Usage: each node's version visible in Nodes.

## [0.48.9] - 2026-12-09

### Added
- **More GPU data**: memory clock (NVIDIA with `clocks.mem`, amdgpu on Linux with `freq2_input`), hot-spot and memory temperature (amdgpu) and, on Windows,
  **Radeon with core and memory clocks, temperatures (edge, memory, hot spot) and fan** read from `atiadlxx.dll` (ships with the driver; nothing to install). They appear on the node card
  and in the allocation. Radeon power draw on Windows is still not shown (the sensor is not identified with certainty).
- **Vulkan versus ROCm** measurement on the Windows RX 7600 XT (in MEDICIONES/BENCHMARKS): ROCm +23 % on prompt, −2 % on generation; the official `win-rocm` package needs the HIP SDK.

## [0.48.8] - 2026-12-09

### Fixed
- **Orphaned `llama-server`/`rpc-server` after an abrupt shutdown** (kill -9, service power cut, restart failure): at startup DLLM terminates those in its own llama.cpp folder
  that were left without a parent process (Linux: parent = init; Windows: nonexistent parent), on nodes too. It does not touch `llama-server`s the user launches on their own outside that
  folder. Tested on Windows (DSH). This way, on any platform, what is not loaded does not take up VRAM; with reload on restart enabled, the models are loaded again afterwards.

## [0.48.7] - 2026-12-09

### Fixed
- **VRAM occupied with no model loaded after updating the orchestrator**: if a model was loading at the moment of the update (e.g. an automatic redistribution),
  its `llama-server` survived the restart (`os.execv` keeps the PID, so it was still a child of the new process) with nobody governing it: 4.2 GB of orphaned VRAM on vAI1.
  Now (1) during the restart no new `llama-server` is launched, and (2) at startup the child `llama-server`/`rpc-server` processes that should not exist are terminated.

## [0.48.6] - 2026-12-09

### Changed
- **Release notes**: the `release` workflow no longer copies just the version's section: it includes all CHANGELOG sections from the last published release
  up to the current one (`scripts/release_notes.py`, with a test), so that a release that gathers several versions describes them all.

## [0.48.5] - 2026-12-09

### Fixed
- **A Windows node did not restart after updating DLLM from the orchestrator** (it stayed on the old version even though the new package was already installed).
  With the agent launched by the scheduled task (`pythonw`, no console) `sys.stdout` is `None` and the restart failed silently; moreover `os.execv` on Windows does not
  quote paths with spaces (`C:\Program Files\...`). Now on Windows a new process is launched with correct quoting (outside the task's job, so that
  it does not die with it) and the current one exits; any restart error is left in the log. Tested on DSH (Windows 11, scheduled task, `pythonw`).
  **A Windows node that already has an earlier version must be restarted by hand once** for it to use this restart.

## [0.48.4] - 2026-12-09

### Fixed
- **Each node's DLLM version was not visible in Nodes** (only in advanced mode): it now appears in each card's header, in amber if it differs from the orchestrator's.

## [0.48.3] - 2026-12-09

### Fixed
- **A model loaded in a slot other than the main one could be deleted** (the model kept appearing as loaded without having a file). Now the check
  looks at all slots (including those that are loading): the API answers `409` and the dashboard marks the model as **loaded** and disables *Delete*.

## [0.48.2] - 2026-12-08

### Documentation
- README, roadmap, installation, troubleshooting and measurements up to date: **CUDA on Linux is tested** (RTX 3060, CUDA 13.5, 64–69 tok/s versus 31–38 with Vulkan);
  what remains untested (CUDA on Windows, ROCm/SYCL, multi-GPU server, modern iGPU, active ufw, graphical installer) and how multiple GPUs are chosen.

### Fixed
- **Connections lost or reset in bursts**: the servers (dashboard/API, Ollama API and agent) listened with the default connection backlog (5): with
  16 clients at once 2 sometimes failed with «Connection reset by peer», and with 200 a third were lost. Now the backlog is 256 (128 in the agent, 64 in the tunnels).
  Found in the full battery on the real cluster.
- **Restoring «as it was» when the tight memory of before no longer fits** (free RAM changes between starts): the same nodes and devices are tried
  without memory figures before falling back to automatic allocation (a model split across three machines was ending up on a single one).

## [0.48.1] - 2026-12-08

### Added
- **Cost of splitting across machines**: self-calibration learns, per node and per model, what a split across two or more machines really costs
  (a small model split between vAI1 and DSH was estimated at ~120 tok/s and ran at ~28). It only learns from splits that use several machines; each device's factors
  are still learned from single-machine splits (previously a slow split inflated a healthy GPU's factor). The cost enters
  the estimate, is shown in the dashboard next to the factors and is taken into account by automatic allocation and *Optimize allocation*.

## [0.48.0] - 2026-12-08

### Added
- **Restore as it was**: on restart, each model returns to the same nodes and devices it had, with the memory it used on each (saved with the
  model and the order in which they were placed), if they are still online and it fits; if not, automatic allocation as before. They are noted in the log.
- **Per-model priority** (`priority` setting, 1-10, default 5; *Model priority* field in the parameters): on restore, the highest-priority ones choose the best
  nodes first, and on optimizing their speed weighs more.
- **Optimize allocation** (*Models → Optimize allocation*, `GET/POST /api/optimize`): tries several placement orders for all loaded models on a trial
  memory ledger and proposes the best (before → after for each model, weighted gain and estimated pause). It is only applied on confirmation: the models that move
  are reloaded with their requests queued. After restoring two or more models it is computed automatically and suggested if worthwhile. It does not move allocations pinned by hand.
- Tests: restore in place and reorder by priority with two simulated nodes, proposal, application and restart.

## [0.47.1] - 2026-12-07

### Fixed
- **Wrong multimodal projector with several models in the same folder** (Ollama downloads all go to `ollama/`): automatic
  detection gave any model without a projector another one's (e.g. Gemma's to Qwen3 or Llama), and loading failed with «mismatch
  between text model and mmproj». Now each projector belongs to the model whose name precedes it (`gemma4-e2b-it-qat` →
  `gemma4-e2b-it-qat-mmproj`); generic ones (`mmproj-F16.gguf` from a Hugging Face repository) are still valid for those in their folder.
  Found when loading four small models at once on the real cluster.
- **Self-calibration with several models at once**: the speed measured while ANOTHER model was generating on the same machines (shared GPU) was
  learned as if it were the allocation's, and the planner ended up believing a healthy GPU was 2-3 times slower (with 4 concurrent models,
  factors of 2.6 and 3.0 were learned on an RTX 3060). Now the measurement only counts if no other slot is generating on those machines.
- **Restarting with many models loaded lost some**: when the service (systemd) stops, the orchestrator and the `llama-server`s die at the same time, the
  watchers «recovered» them during shutdown and the saved model list was rewritten with those that kept coming back (with 7 models only
  4 came back). Now, on receiving SIGTERM, the watchers recover nothing and the saved list is left untouched.
- `scripts/run_tests.py` no longer fails on a Windows console with cp1252 (the ✓/✗); the telemetry tests do not depend on the machine being
  Windows.

### Tested on the real cluster (0.47.1)
- Up to **7 models at once** (four small chat models, embeddings, reranking and Qwen3-VL 30B) on vAI1 (CUDA) + DSH (Vulkan, Windows):
  chat, vision, tools, `/v1/responses`, `/v1/embeddings`, `/v1/rerank`, 16 simultaneous requests spread across models and 10 to the same
  model with queueing, recovery on killing a `llama-server` and on restarting the Windows agent, full orchestrator restart with
  restoration of all 7, copy of a 4.3 GB model between two DLLMs over the network (identical SHA-256 fingerprint) and the CPU/GPU measurement on CUDA and on
  Vulkan/Windows.

## [0.47.0] - 2026-12-07

### Added
- **Laptops with dedicated and integrated GPU**: by default the dedicated one is lent (even if small) and not the integrated one, which shares
  the RAM the CPU already offers; the integrated one can still be chosen in *Device*.
- **Measure CPU and GPU** now tests all the node's devices (each GPU and the CPU), shows them together and, if another GPU is faster
  than the lent one, offers *Use that GPU*. The agent accepts `device` with a specific device name in `/rpc/start`.
- **Measurement recommendation** when a node has several compute sources (integrated GPU, old GPU or two different GPUs): a warning in
  *Nodes* and on its card with **Measure now** and **Ignore** (`bench_ignore`). A measurement made with other devices no longer counts and
  is recommended again; automatic allocation keeps working without measuring (it uses the usual conservative rules).
- Bandwidth of old and mobile GPUs (GT 7xx/9xxM, MX, Quadro K/P…) and a conservative estimate (40 GB/s) for an unknown old one,
  instead of assuming a desktop GPU.
- Documentation up to date: README (EN/ES), INTEGRACIONES (Responses and rerank), DESARROLLO (new tests and simulated binaries), SOLUCIÓN DE
  PROBLEMAS (multiple GPUs, hybrids, old GPUs, CUDA on Linux), SEGURIDAD (CPU/GPU measurement), ROADMAP and the version of the manifests in
  `packaging/`.

## [0.46.1] - 2026-12-07

### Fixed
- **Integrated GPU on Windows**: the monitor measures its VRAM with the dedicated memory **and the memory shared** with RAM (the integrated one
  mostly uses the shared one and looked almost empty). The «GPU Adapter Memory → Shared Usage» counter is used if Windows offers it.
- The agent wrote «no usable accelerator» in the log even when there was a GPU (the text only).

## [0.46.0] - 2026-12-07

### Added
- **Integrated GPUs** (laptops and APUs: Intel UHD/Iris Xe/Arc, Radeon Graphics/Vega/780M…): they are recognized by name and their
  memory is treated as the machine's RAM: it is limited by free RAM, counted **only once** (the node no longer offers «VRAM + RAM»
  that were the same memory) and reservations go to the RAM dimension. Their estimated speed uses the RAM bandwidth.
- **Warnings for old GPUs** (UHD 6xx, HD Graphics, Vega, Quadro K, GTX 7xx…): the node card warns that they may perform
  worse than the CPU. An unmeasured old iGPU is used as CPU in automatic allocation.
- **Measure CPU and GPU** (*Nodes → Configure*, `POST /api/node/devbench`): `llama-bench` over RPC with a small model and each
  device; the result decides GPU or CPU automatically. `igpu_mode` setting (`auto`/`gpu`/`cpu`) per node.
- Tests: detection of iGPUs and old GPUs, iGPU memory, choice and allocation on a simulated node, and the measurement with a simulated
  `llama-bench`.

## [0.45.0] - 2026-12-07

### Added
- **Machines with several GPUs as a single node** (servers): the agent lends all identical GPUs (same model and family) (or those chosen: *Device → All GPUs*) and exposes them in a single `rpc-server` (`-d GPU0,GPU1`), with one
  tunnel and one network hop. Allocation uses one entry per GPU, the memory ledger reserves per GPU and the machine's RAM and CPU
  are counted once. A model that fits on one GPU uses one; a larger one is split across several.
- Monitor and Nodes: the machine is shown on a single card with the usage, VRAM, temperature and power draw of each lent GPU.
- **Windows**: it warns that only one GPU per machine is lent and lists the GPUs llama.cpp sees (without per-GPU usage).
- Tests: GPU selection, allocation across GPUs on the same machine and real loading with an agent of three simulated GPUs.

## [0.44.0] - 2026-12-07

### Added
- **Several GPUs in one machine** (server, or NVIDIA + AMD): telemetry lists all the machine's GPUs and marks the one DLLM lends;
  the node card shows them within the same node and indicates how many the installed llama.cpp sees.

### Fixed
- On a machine with NVIDIA and AMD, the lent GPU could show the other's data (usage, temperature, power draw): now
  only GPUs from the same manufacturer are associated.

## [0.43.1] - 2026-12-07

### Fixed
- **CUDA on Linux**: the runtime package (`cudart`, `libcublas`…) is extracted into a folder different from `llama-server`'s
  and the loader did not find it, so `llama.cpp` with CUDA «did not see the GPU» even though the driver was
  correct. Now those libraries are linked next to the executables. Found when testing CUDA on an RTX 3060.

### Added
- `packaging/`: `deb/build-deb.sh` (tested: it builds the `.deb` and `dllm --version` works when extracted) and **untested**
  drafts of Dockerfile/compose, Scoop manifest and winget manifest (see `packaging/README-PACKAGING.md`).

### Changed
- `docs/ROADMAP.md` and `docs/es/ROADMAP.md` rewritten with the real status.

## [0.43.0] - 2026-12-06

### Added
- **`POST /v1/responses`** (OpenAI's Responses API): translated to chat/completions with instructions, messages, images
  (`input_image`), function tools and their result, JSON format (`text.format`) and streaming with the `response.*`
  events. Stateless: `previous_response_id` and hosted tools (web search, etc.) are rejected with `400`.
- **`POST /v1/rerank`** (reorder documents for RAG): a model with the `reranking: true` setting is started with
  `--reranking`, advertises the `rerank` capability in `/v1/models` and only serves that route. Dashboard: «Reranking mode» selector.
- Tests: translation and chunked streaming of Responses, and end-to-end tests of both routes.

## [0.42.0] - 2026-12-06

### Added
- **Copy models from another DLLM on the network** (*Add models → Another DLLM*): instead of downloading them again from the internet.
  Resumable, with its vision projector and verified with the SHA-256 fingerprint published by the other DLLM
  (`GET /api/models/info`, `GET /api/models/file` with `Range`; `models` permission).
- **Saved SHA-256 fingerprints** (`.dllm-sha256.json`) on download or copy, and a **Verify** button: it detects a file
  damaged on disk.
- The installed models table shows **when each one was last loaded** and whether its fingerprint is verified.

## [0.41.0] - 2026-12-06

### Added
- **Admission queue with per-model priorities** (`dllm/gate.py`): each model serves at once as many requests as
  it has parallel slots (`parallel` or llama-server's 4) and the rest wait ordered by priority (1–9, by
  arrival at equal priority). Per-user priority (*Users → Priority*, 5 by default; without a key, 7) and, for
  administrators, the `X-DLLM-Priority` header. «Queued» notice in streaming; `429` after `DLLM_QUEUE_WAIT` s.
- **The queue is visible**: waiting requests, p95 wait and slots in use per model (Models table, `/api/state`) and in
  Prometheus (`dllm_slot_queued_requests`, `dllm_slot_queue_wait_p95_ms`).
- **Session affinity**: with `parallel` set, a conversation returns to the llama-server slot it used (`id_slot`)
  if it is free, to make use of its context cache.

## [0.40.0] - 2026-12-06

### Added
- **Models are remembered** (`loaded.json`): when the orchestrator restarts (update, reboot, power cut) the pinned
  models that were loaded reload by themselves when the nodes they used come back (waits up to 2 min).
  Shutting down is not unloading; what you unload by hand is not reloaded. *Reload models when DLLM restarts* option.
- **Prudent automatic redistribution**: it is only applied on its own if it gains at least 30 % and the model has had 5 min without
  activity (`rebalance_min_gain_pct`, `rebalance_idle_s`, in advanced mode). The proposal shows the gain and the estimated
  pause, and below those minimums it remains a proposal.
- **Adaptive VRAM margin**: a GPU leaves 4 % of its VRAM (256 MiB–1 GiB) instead of a fixed 1 GiB (a 12 GiB RTX 3060
  goes from contributing 10.6 to 11.2 GiB). If VRAM runs short on loading, it learns 512 MiB more margin on that GPU and retries
  once (`vram_margin`, `vram_margin_reset`).
- **Request retry**: if `llama-server` dies with the request unanswered, it is retried once after
  recovery (in streaming, with the wait notice). If it dies mid-response, the client receives a clear error event
  and `[DONE]`, not a silent cut.
- Restarts retry binding to the port for 20 s (`DLLM_BIND_WAIT`) instead of exiting (race with the previous process
  when updating); the Windows task allows 10 restarts per failure (previously 3).
- Dashboard: the chat shows the wait notice in the bubble (not just «thinking…»); mobile layout.

### Changed
- A GPU with a margin other than 1 GiB (`--reserve-gb`) is respected as is.

## [0.39.0] - 2026-12-06

### Changed
- **`orchestrator.py` split** (3,750 lines): the base (`orch_base.py`: states, nodes, calls to the agents), the
  `Cluster` methods by topic (`cl_opts`, `cl_plan`, `cl_slots`, `cl_engine`, `cl_rebalance`, `cl_nodes`,
  `cl_metrics`) and the HTTP handler (`api_http.py`). The core (`Cluster`, `run`) and the re-exports remain in
  `orchestrator.py`: `from dllm import orchestrator` works the same. No behavior changes.
- **Faster tests**: `python scripts/run_tests.py` runs one process per module and in parallel (~2 min instead of ~5),
  with `--fast` (without the end-to-end tests, seconds) and each module's time. E2E tests carry
  `@slow`; `DLLM_SLOT_PORTS=from-to` sets `llama-server`'s internal port range (each parallel process
  uses a different one).
- The allocation tests (`test_targets`) do not use self-calibration (it depended on the machine's load).

### Fixed
- The review of allocations after downloading a model is retried at 5, 12 and 25 s (previously, only once at 5 s, and
  if the memory had not been fully freed yet one had to wait for the 30 s sweep).


## [0.38.3] - 2026-12-03

### Fixed
- **When the main model was unloaded, the others took up to 30 s to use the freed memory.** The quick placement check
  (after ~5 s) only ran when a secondary model was unloaded; with the main one you had to wait for the periodic sweep.
  It now runs in both cases.
- Placement tests (`test_targets`) are now independent of each other: test 7 starts with an empty cluster and test 11
  cleans up even if it fails. On the GitHub runner (slower) both failed and the release had not been published since 0.37.0.

## [0.38.2] - 2026-12-03

### Fixed
- **Tests no longer shut down the machine's real DLLM.** `test_cleanup` tested `cleanup.kill_all()` without a filter,
  which kills every DLLM process on the machine: running the suite on a node in service restarted its DLLM and unloaded
  the models. It now only acts on the process the test itself creates.
- The uninstaller (0.37.1) set `DLLM_LANG` in the process environment to keep translating after deleting the program;
  it is now stored inside the language module, so other processes and the rest of the tests do not inherit it.

## [0.38.1] - 2026-12-03

### Changed
- **Documentation with real screenshots** of the test cluster (two GPUs and a CPU node): Monitor, Nodes, Models,
  Connect and Chat replace the simulated-data ones (README, USAGE/USO). IP addresses and the key are replaced by
  examples.

### Fixed
- English dashboard: the source of a node's contribution ("recommended", "fixed", "pinned on the node") and the
  number of requests per model were shown in Spanish.

## [0.38.0] - 2026-12-03

### Changed
- **Keyless access to the models, in *Connect*** (previously in *Users*): it sits next to the URL, the key and the
  configuration examples, which is where people look for it. Only users with the `users` permission can see and change it.
- **Notice while the model reloads**: if a streaming request (`/v1/chat/completions` or `/api/chat` of the Ollama
  API) arrives during a reload or redistribution, it waits in the queue without being cancelled and the response starts
  immediately with a notice every ~10 s ("⏳ The model is being reloaded… will not be cancelled", "⏳ Still waiting (35 s)…")
  sent as reasoning (`reasoning_content`; in Ollama, `message.thinking`): clients show it separately and it does not
  enter the response or the history. Non-streaming requests wait without a notice. The Ollama API also passes through
  the reasoning of models that emit it.
- **Authorship in "About"**: the footer of the dashboard, the wizard and the uninstaller shows only the license and the link
  to the source code; the full authorship and copyright are in **About** (at the bottom) and in the new command
  `dllm about`. `dllm --version`, the help, the orchestrator startup and the terminal wizard show a short line
  pointing to `dllm about`. The README and packages point to `NOTICE`. Legal notices remain accessible from
  all interfaces, as the AGPL requires; `NOTICE` reflects this in its examples.

## [0.37.6] - 2026-12-03

### Fixed
- **A hot redistribution or reload was mistaken for a model crash.** When loading started, the slot still showed "ready"
  while the previous `llama-server` was being stopped (with a large model on GPU this takes a while): the watchdog saw
  it as dead and moved it to "recovering" (and logged it as a failure), and the reload stopped holding new requests,
  which received `503 model not ready (state RECOVERING)` instead of waiting in the queue. Seen in real use after a long
  request: autocalibration proposed a faster placement and the automatic redistribution cut off the chat. The state now
  switches to "loading" before anything is stopped.

## [0.37.5] - 2026-12-03

### Fixed
- **A GPU node contributed less VRAM than it has** (automatic mode, recommended value). The agent measures free
  VRAM again every minute, but only held off if its own `rpc-server` was running: on the orchestrator's machine the model
  is run by `llama-server`, so it measured with a model loaded and kept that figure. Seen in real use with a 12 GB RTX 3060:
  it contributed 8.5 GB instead of ~10.6, 12 layers fit instead of 18 and Qwen3-VL-30B-A3B ran at 24 tok/s instead
  of 50. It now only measures when no DLLM llama.cpp engine is running on the machine, and the orchestrator uses that
  measurement as is (without adding what the models reserve, which would count twice). With older agents the previous
  correction is kept.

## [0.37.4] - 2026-12-03

### Changed
- **Strengthened license (still GNU AGPL-3.0-or-later)**. `NOTICE` extends the additional terms of
  section 7: attribution to the original author must also appear in the documentation of any derivative work (7.b), and
  the license does not grant use of the name "DLLM" or of its author's name to present derivatives as the original or as
  endorsed by it (7.e). It adds an "in practice" summary and the English translation of the additional terms.
  The README (English and Spanish) summarizes the same: free use for individuals and companies, nobody can close it, the
  original authorship is always preserved.

## [0.37.3] - 2026-12-03

### Fixed
- **Cleaner log**: when a client drops the connection mid-request (the browser closes keep-alive connections, a phone
  switches networks…), the dashboard, the Ollama API and the agents no longer write a
  `ConnectionResetError`/`BrokenPipeError` trace to the log. Other errors are still shown in full.

## [0.37.2] - 2026-12-03

### Added
- **OpenAI API on the Ollama port** (`http://IP:11434/v1/*`): like a real Ollama, which also offers it on its
  port. The AnythingLLM mobile app with the Ollama provider sends its requests there and was getting
  `404 "route not found"`. It is passed as is to the orchestrator's OpenAI proxy (streaming too), with the same access
  rules as the rest of the Ollama API (API key or keyless inference from trusted networks).
- Unknown routes of the Ollama API are recorded in *Logs* with method, path and IP, to see what a client requests.

## [0.37.1] - 2026-12-03

### Fixed
- **Terminal wizard in English**: the installation steps ("[3/6] ✓ Guardar configuración: …") appeared in
  Spanish even when English was chosen, because the terminal took every line starting with "[" to be JSON. Now only
  lines that really are JSON are left untranslated; the label and detail of each step are translated separately
  and only once (translating twice broke words: "GPU detected" → "GPU oftected"). Download progress
  is shown as "[vulkan] descargando … · 64%".
- **Uninstalling with `dllm uninstall --purge`** ended with `FileNotFoundError` and "lost sys.stderr" (seen on
  Windows; also on Linux): it deleted `dllm.pyz` itself and then could not read the dictionaries to show the
  result. They are now loaded before deleting, and the terminal writes the untranslated text if it ever cannot
  translate it. The uninstall already completed; only the final message failed.

## [0.37.0] - 2026-12-03

Supported systems: **Linux and Windows**. macOS is out of the project for now.

### Added
- **Automatic firewall on Linux and Windows**: opening and closing DLLM ports no longer requires commands.
  - Linux (ufw or firewalld): the wizard installs, using `sudo` once, a root-owned helper
    (`/usr/local/libexec/dllm-firewall`) and a sudo rule that only allows running that script. It only accepts numeric
    ports, tcp/udp and an IP/CIDR source, only touches the rules it opened (remembered in `/var/lib/dllm-firewall`) and does not
    run anything the user can modify. With no active firewall it does nothing.
  - Windows: one `DLLM` rule per program (DLLM's Python), TCP and UDP, without fixing ports and limited to the orchestrator
    (node) or to the local network; it replaces the per-port rules (`DLLM-agente`, `DLLM-beacon`, `DLLM-API`, `DLLM-Ollama`).
  - It is synchronized when DLLM starts and when a port is changed from the dashboard (opens the new one, closes the old one) and is removed on
    uninstall. New command `dllm firewall status|setup|sync|remove`.
- Includes what was in 0.36.0 (keyless inference from trusted networks, Ollama port configurable on the fly).

### Removed
- **macOS**: `Install-DLLM.command` and `Uninstall-DLLM.command` launchers, LaunchAgent service, llama.cpp packages
  for macOS and Metal backend, `ioreg` telemetry, `vm_stat` memory, `osascript` folder picker and
  macOS in CI. On macOS, `dllm` exits with a clear message; `scripts/install.sh` only supports Linux.

### Changed
- Documentation (English and Spanish) for Linux and Windows only, with the automatic firewall; the README status
  reflects the real tests (Linux + Windows cluster, two GPUs, vision, tools, autocalibration).

## [0.36.0] - 2026-12-02

### Added
- **Keyless inference** (disabled by default) for clients that cannot send a key: *Users → Keyless access to
  the models* with **trusted networks** (e.g. `192.168.1.0/24`) and an **"from any network"** checkbox
  with a warning that it is less secure. Only `/v1/*` and the Ollama API; the dashboard and administration still ask for
  a user or key; cross-origin browser requests are rejected; every change is logged as a security event. API
  `POST /api/users/open-inference`; *Connect* warns when no key is needed from your network (`keyless` in
  `/api/access`).
- **Ollama-compatible API port configurable from the dashboard** (*Connect*, advanced mode): it is changed on the
  fly without restarting and saved in `config.json` (`0` = disabled). API `POST /api/system/ollama-port`.

### Fixed
- Windows: the installer did not open the Ollama-compatible API port in the firewall for an exposed orchestrator,
  so it was unreachable from the network. New `DLLM-Ollama` rule (removed on uninstall).

## [0.35.0] - 2026-12-02

### Added
- **Vision projector on GPU**: in automatic mode (new per-model setting *Vision projector*, `mmproj_device`:
  `auto`/`cpu`) it goes to the orchestrator's GPU if there is room; the planner **reserves** its memory (projector +
  buffers) before distributing the layers and llama-server uses it with `--mmproj-device`. If the orchestrator has no GPU, if
  it does not fit in the placement or if there is no room, it stays on the CPU and the plan says why (`mmproj` field of the plan, 👁 line in
  the dashboard). Measured with Qwen3-VL-30B-A3B and a 1280×960 photo: from 18.3 s on CPU to 1.9–8.2 s on the RTX 3060.
- A node's GPU is not used for the projector: llama.cpp (b12856) does not support it on an RPC device (`rpc-server`
  crashes with "graph with uid N not found"); it is prepared (`MMPROJ_REMOTE`) in case a version fixes it.

## [0.34.9] - 2026-12-02

### Fixed
- When deleting a model, its vision projector (`*-mmproj.gguf`, 1-2 GB) was left undeleted. Now the one
  bearing its name is deleted and, if no model remains in the folder, any remaining ones; never one that another model has chosen
  in its settings.

## [0.34.8] - 2026-12-02

### Fixed
- Monitor: with 0.34.7 the live speed alternated between zeros and spikes with several models loaded, because each slot
  still started its own metrics loop and all of them read all the slots at once. There is now a single loop.

## [0.34.7] - 2026-12-02

### Fixed
- Monitor: "Tokens/s (generation)" only counted the main model (slot 0): when using another loaded model (e.g. one on
  CPU in another slot) it showed 0. It now sums **all** loaded models, like "Requests in progress".
- The live speed only moved when each request finished (llama.cpp adds the tokens at the end): llama-server's
  `/slots` is now also read (tokens each in-progress request has so far), so it is visible while generating.
- A single loop reads the metrics of all loaded llama-servers (each slot had its own).

## [0.34.6] - 2026-12-02

### Added
- Connect and integration documentation: AnythingLLM also with the **Ollama** provider (URL of port 11434 and the
  API key in *Authentication Token*), a notice that **Ollama Keep Alive has no effect** (DLLM decides which models stay
  in memory; `keep_alive` is accepted and ignored), recommended *Max Tokens* and a real screenshot.

### Fixed
- The **Copy** buttons (model names, API keys, join code, *Connect* snippets, webhook secret)
  copied nothing with the dashboard opened over `http://IP`: `navigator.clipboard` only exists on secure pages (HTTPS or
  localhost) and the fallback only selected the text. It now copies over HTTP too (hidden textarea +
  `execCommand('copy')`) and the button confirms "✓ Copied" or warns if you have to copy manually. Also in the
  install wizard.

## [0.34.5] - 2026-12-02

### Fixed
- Ollama-compatible API: if port 11434 was in use by another program (a real Ollama on the same machine), it
  stayed disabled while the dashboard kept advertising 11434, so clients such as AnythingLLM talked to the other
  Ollama and did not see DLLM's models. It now opens on the next free port (11435…), warns in Logs and the
  dashboard (*Connect → Ollama*) shows the real port and the reason. `/api/access` returns the real port and
  `ollama_note`.

## [0.34.4] - 2026-12-02

### Fixed
- Monitor: "Tokens/s (generation)" gave false spikes (a 2,000-token response appeared as ~1,000 tok/s) and 0
  while generating, because llama.cpp adds the tokens at the end of each request and they were divided by the 2 s
  window. It now divides by the time llama.cpp says it spent generating and, during generation, keeps
  the last measured value. Same for prompt tokens/s.

### Added
- Documentation: real screenshots of three models in memory on three machines and of the monitor.

## [0.34.3] - 2026-12-02

### Fixed
- When renaming a node, what autocalibration had learned was lost (it is stored by name); it now moves to the new
  name like settings, templates and placements.
- The plan showed the name carried by the GGUF (`general.name`), which is set by whoever packages it and is sometimes misleading (a
  Qwen3-30B-A3B Q4_K_M was shown as "Qwen3 30B Gptq Fp16"); it now shows the file name.

### Added
- Documentation: real screenshot of a model split across two GPUs on two machines in the reference measurements.

## [0.34.2] - 2026-12-02

Tested on Windows 11 (full suite, orchestrator, node, uninstall and reinstall).

### Fixed
- Windows: another process could listen on the same port as the agent or the orchestrator (`SO_REUSEADDR` on Windows allows
  it) and both "worked", splitting the connections; the port is now exclusive (`SO_EXCLUSIVEADDRUSE`) and,
  if it is busy, DLLM exits with a clear message as on Linux.
- Windows: model and node settings were saved with the system encoding (cp1252): an emoji or a
  character outside cp1252 (e.g. a system prompt in Japanese) made saving fail, and the copies were not
  portable between Windows and Linux. They are now saved as ASCII (`\uXXXX`), readable on any system.
- Windows: llama.cpp output (`rpc-server`, `--version`) and `dllm.pyz --version` is read as UTF-8; with cp1252
  some characters broke the read.
- English uninstaller: "borrado …" and "procesos cerrados: …" appeared untranslated (sentences with values after
  a bullet).
- Tests that only worked on Linux (POSIX paths, RAPL, 600 permissions, UTC time zone, files without `encoding`):
  they now pass or are skipped with a reason on Windows (347 tests, 0 failures).

## [0.34.1] - 2026-12-02

### Added
- Documentation: **reference measurements** (`docs/BENCHMARKS.md`, `docs/es/MEDICIONES.md`) with real speeds per
  model and placement (RTX 3060, CPU and RX 7600 XT), estimation accuracy and learned factors.

### Fixed
- Windows: a node installed as administrator starts **with the machine**, whether or not someone is logged in
  (scheduled task at startup, as the installing user and without storing a password). Before, it only started when that same user
  logged in: with another user on the machine, or with nobody logged in, the node did not start. Without administrator
  permissions the logon start is kept and the installer warns about it.
- Windows: the scheduled task was created with `schtasks` default limits, which **stop the task after 72 h**
  (the node stopped working after 3 days), do not start it on battery and do not restart it on failure. It is now created with
  PowerShell with no time limit, also on battery and with 3 retries (`schtasks` remains as a last resort).
- Windows: the installer and the other commands crashed with `UnicodeEncodeError` when writing "✓"/"✗" if the output
  was not going to a console (over SSH, to a pipe or to a cp1252 file); that output is now UTF-8.
- Autocalibration: with the model split across several devices (e.g. two GPUs), each was only corrected
  in proportion to its share and the total estimate moved by half; the correction is now distributed so the total
  moves by the right amount (converges in one or two requests for splits as well).

## [0.34.0] - 2026-12-02

### Added
- **Speed estimate autocalibration**: the orchestrator measures the real generation speed of the loaded
  models (llama-server `/metrics`, with a single request in progress) and learns a factor per node, device
  (GPU/RAM) and model type (dense/MoE) that corrects the estimate; automatic placement and automatic
  redistribution thus choose using real speeds. There is also a factor per model and device, which takes over once that
  model has been measured (each model deviates in its own way); the first measurements take the true average, so it converges
  in one or two requests. It is stored in `~/.dllm/calibration.json`. Dashboard: switch (enabled
  by default), learned factors and *Reset calibration*; each loaded model shows the measured generation next
  to the estimated one. API `GET/POST /api/calibration`, `calibration` and `cluster_opts.auto_calibrate` fields in `/api/state`.

## [0.33.0] - 2026-12-02

### Added
- **Automatic placement by speed** (`speed` strategy, the new default): picks the combination with the lowest estimated time
  per token, counting each device's memory and the cost of each network hop. First the machine's GPU;
  if the model does not fit, the fastest among that machine's RAM (no network) and another machine's GPU; and so on with more
  machines. Search by machines: exhaustive up to 12 and greedy with local improvement above that (scales to large farms);
  placements within 5 % of the fastest are considered equal and the one with fewer network hops wins.
- **Configurable strategy**: per cluster (dashboard: *Automatic placement strategy*; API
  `POST /api/cluster/settings {"plan_strategy": "speed"|"compact"}`, `cluster_opts.plan_strategy` field in
  `/api/state`) and per model (`plan_strategy` setting). `compact` keeps the previous criterion (all GPUs before
  any RAM and fewer hops). The plan states the strategy used (`strategy`).

### Changed
- The tok/s estimate counts the real cost of each network hop (RPC round trips, fixed cost and activations),
  not just the RTT, and uses a different efficiency for CPU/RAM (0.45) and GPU (0.75), calibrated with real models
  (Gemma 4, Qwen3, DeepSeek-R1, gpt-oss) on an RTX 3060 + CPU.
- **Active bytes per token**: the GGUF tensor table is read; in a MoE only the active experts count and the
  embedding tables do not count (one row per token). Before, a MoE such as Qwen3-30B-A3B or gpt-oss-20b was estimated 5-7
  times slower than reality and placement compared it badly with other models. The CPU part of a MoE counts as 1.6×
  slower (measured).
- GPU bandwidth by model (table of common NVIDIA, AMD and Intel GPUs; before it was 300 GB/s for all).
- The agent always measures its RAM bandwidth, also on GPU nodes (`ram_bw_gbps`): before, the RAM of a
  GPU node was assumed to be 20 GB/s and that of a CPU-only node was measured, so placement could prefer another machine's
  CPU over its own RAM without being faster.
- Automatic redistribution with the `speed` strategy proposes or applies any placement that is at least 15 % faster
  (before it also required more bytes on GPU).

### Fixed
- Choosing the same node twice in "Where to run it" (once with GPU and once with CPU) kept only the last and the GPU
  went unused; it now equals GPU + RAM and the memory caps of both entries are kept.
- In Monitor/Nodes, a model split between the GPU and RAM of the same node counted as two models and appeared with two
  labels; it is now one model with one label ("GPU 10.0 GiB + CPU 12.0 GiB").

## [0.32.1] - 2026-12-01

### Changed
- Dashboard with more spacing between blocks: the sections of each tab are no longer stuck together and there is a bit more
  inner margin between cards, rows and cells.

### Fixed
- On narrow screens (mobile) some tabs (Models, Connect, Logs, Users) overflowed on the right.

## [0.32.0] - 2026-11-30

### Added
- **Rename a node** from the dashboard (Nodes → Configure): its agent changes it (stored in its
  configuration) and its settings, templates and placements are moved over. API `POST /api/node/rename`.
- **List view in Nodes** (as in Monitor): one expandable row per node; the view and open rows are remembered.
- **Network classification (T0–T3) editable** by administrators: T1 thresholds (Mbps and RTT), T3 (RTT) and minimum
  speed to use a node, with a defaults button; it reclassifies existing measurements. API
  `POST /api/cluster/tiers` (`system` permission), `tiers` field in `/api/state`.

### Fixed
- The network measurement box reopened with every refresh after being closed: it now stays closed until the
  next measurement; while measuring it can be hidden (it continues in the background).

## [0.31.0] - 2026-11-30

### Added
- Redistributing or simulating with a hand-picked placement that does not fit: a warning is shown before touching anything and it **proposes which nodes
  to add and with how much memory** (only what is needed, computed on the spot); *Use this suggestion* fills in the form.
- If loading with the new placement fails, the model automatically returns to the previous placement.

### Fixed
- Applying a redistribution that did not fit left the model in error: it is now checked beforehand and nothing is changed.
- Load progress stuck at "0 %" with real llama.cpp builds that do not write progress dots: it is now also
  measured by the bytes sent to the nodes (tunnels) and, in direct mode on Linux, by what is read from the model; with no data,
  an indeterminate bar instead of "0 %".
- The dropdowns and sliders in *Where to run it* closed with the dashboard's 2 s refresh.
- *No reasoning* only appears if the model's template supports it (`enable_thinking` or `reasoning_effort`).

## [0.30.0] - 2026-11-30

### Added
- **Redistribute a loaded model** (Models in memory → ⚖ Redistribute): the load form edits that slot's placement
  starting from the current one (e.g. limit a GPU's VRAM to half so the rest goes to its RAM and another model fits), it is
  simulated and applied with confirmation by hot-reloading it (requests queued).
- **Redistribution proposal** when faster memory is freed (e.g. VRAM when unloading another model): "⚡ Can go
  faster" with Simulate/Apply on models in automatic placement that would run at least 15 % faster.
- Optional **automatic redistribution** (disabled by default): it applies it on its own if the model is idle, at most
  once every 10 minutes per model.
- Dashboard notice when the connection to the orchestrator is lost.
- API: `POST /api/redistribute`, `POST /api/cluster/settings` (stored in `~/.dllm/cluster_opts.json`, included in
  backups); `rebalance` (per slot) and `cluster_opts` fields.

## [0.29.0] - 2026-11-30

### Added
- **Model load progress**: phase (planning, starting rpc-server, loading weights, preparing the
  context), bar with the % of weights loaded (the dots llama.cpp writes for every 1 %), elapsed time and
  estimate of what remains, in *Models in memory*, in the header's model list and in the header.
  API: `progress` field of each slot in `/api/state`.

## [0.28.0] - 2026-11-30

### Added
- Chat: **No reasoning** checkbox per tab (`chat_template_kwargs.enable_thinking=false`; models whose template
  supports it).
- Node telemetry: CPU frequency (Linux) and CPU power via RAPL (Linux, if readable).

### Changed
- Chat details: each row shows only what applies to where that part runs: on GPU, GPU usage, VRAM, clock,
  temperature and power (with its name); on RAM/CPU, CPU usage, RAM, frequency and CPU power.

## [0.27.2] - 2026-11-30

### Fixed
- *Load or simulate a model*: after loading a second model the main model's placement was shown again. It now shows the
  placement of the model chosen in the selector (if it is loaded in any slot) or nothing, and the previous
  simulation is cleared when changing model.

## [0.27.1] - 2026-11-30

### Changed
- **Unloading** a model asks for confirmation (as *Delete* already did), warning that in-progress requests are cut off.

## [0.27.0] - 2026-11-30

### Added
- **Details in the test chat** (checkbox per tab): the model's reasoning (llama.cpp `reasoning_content`,
  collapsible) and a live panel with where the model runs (node, GPU or RAM, layers, memory), CPU, RAM, GPU usage,
  VRAM and power of each node, tokens generated so far and the tab's totals. The statistics of each response
  include the reasoning tokens.

### Fixed
- The GPU consumption (W/Wh) of chat responses was only measured with the Monitor tab open: it is now always measured
  while the model responds.
- With a reasoning model, the response showed "…" while it thought; it now shows "thinking…".

## [0.26.2] - 2026-11-30

### Fixed
- *Also update the nodes afterwards* (when updating the orchestrator from the dashboard): instead of a single attempt
  at 45 s, which did not reach nodes that had not yet reconnected, the new version is sent to each node as
  soon as it returns (up to 5 minutes). The dashboard shows the node as "Queued" and then "Updating…" until it returns with the
  new version.

## [0.26.1] - 2026-11-30

### Fixed
- Switching to CUDA on Linux left the node on CPU only when the CUDA runtime was missing (llama.cpp silently skips the
  backend if a library is missing). Now, if the new backend does not see the GPU that the previous one did, the node goes back to the
  previous one and explains why (the missing libraries, according to `ldd`). The warning "there is a GPU but this llama.cpp does not
  use it" also states the reason.
- The "Installing…" message when switching backends never disappeared: it now shows the result (detected device or
  error).

## [0.26.0] - 2026-11-30

### Added
- **Chat in tabs**: several conversations open at once, each with its own model, to test several models in
  parallel.
- **Statistics for each chat response**: tok/s, first token, prompt tokens (and their speed) and response tokens,
  duration and approximate GPU consumption (W and Wh) if the nodes report it; summary per tab.

### Fixed
- Changing a node's llama.cpp engine (e.g. Vulkan → CUDA) failed with "the orchestrator's llama.cpp version is
  unknown": the version is now detected again and, failing that, the one stored in the configuration or the node's own is used.

## [0.25.0] - 2026-11-30

### Added
- **Monitor in list view** (View → ☰ List): one summary row per node that expands into the full card;
  the view and open rows are remembered.
- **Tracking when updating DLLM on a node**: "Updating…" on its card and a green-checkmark notice when it returns with
  the new version (or an error notice if it does not return within 4 minutes).
- **Header with several models**: an "N models ▾" button (with how many are loading or failing) opens the list with the state of
  each one, instead of piling them up.

## [0.24.1] - 2026-11-30

### Fixed
- Automatic rollback test adapted to the startup check counting only once per process (0.24.0
  was released with that test failing).

## [0.24.0] - 2026-11-30

### Added
- **Update DLLM from the dashboard** (System → Update DLLM, and "⬆ X.Y.Z" button in the header if there is a new
  version): it checks GitHub (published releases with sha256 from `SHA256SUMS`, or the main branch built on the
  orchestrator itself), tests the package, saves the previous one, stops the models, restarts and rolls back on its own if it does not start;
  option to also update the nodes when it comes back. API `/api/update/check|apply|status`.
- The automatic rollback of an update now also protects the orchestrator (not just the nodes).

## [0.23.0] - 2026-11-30

### Added
- **Change a node's llama.cpp backend from the dashboard** (Nodes → Configure → llama.cpp): e.g. Vulkan → CUDA
  on an NVIDIA. It downloads the same version as the orchestrator for that backend (official, sha256), restarts `rpc-server`
  and detects the GPU again; on the orchestrator itself, direct mode also switches to it. API `POST /api/nodes/backend`.

### Fixed
- "recommended: 10 MB" in Configure with a model already loaded on that GPU (same cause as the 133 MB contribution).
- Untranslated texts in Configure ("y", "estimado", the "Configurar …" title).

## [0.22.0] - 2026-11-30

### Added
- **Chat with model selector** when several are loaded.
- The header shows **all loaded models** and the state that matters most (e.g. LOADING while a second model
  loads); before, only the main one. All are served through `/v1` (and the Ollama API) by choosing with `model`; Connect
  explains it.
- The result of *Test tools* appears as a non-blocking notice on the page (before, a popup window).

### Fixed
- With a model on a node's GPU in automatic mode, its VRAM contribution appeared as the remaining free VRAM (e.g.
  "of 133 MB") and the planner treated it as almost full; the space taken by our own models is now added back.
- Reloading or replacing a model that uses a node's RAM could "not fit" in its own place: the measured free RAM
  already discounted that same model.

## [0.21.0] - 2026-11-30

### Changed
- **Monitor by blocks**: each node shows the same blocks in the same order and at the same height (GPU, Power and
  temperature, CPU, RAM, Network, Models). If data is missing, the reason is stated: *Offline*, *No GPU*, *Not in
  use*, *No data* or *Error*.

## [0.20.0] - 2026-11-30

### Added
- **The wizard asks for the language first** (English by default) if `DLLM_LANG` is not set; the one-command installers no
  longer infer it from the system language.
- **Existing installation**: the wizard shows its version, role, name and folder and offers *Update keeping
  all the configuration* (or *Repair* if it is the same version), *Reconfigure*, *Reinstall from scratch* (with a prior backup)
  or *Uninstall*. The configuration stores the installed version.

### Fixed
- **A node claimed without a code asked to be claimed again after restarting**: the service started the agent
  without `config_file` and the secret received (and the updated llama.cpp version or limits changed from the dashboard)
  were not saved to `config.json`.
- **"bad local file header" error in the dashboard after reinstalling**: the wizard replaced `dllm.pyz` while DLLM was running
  and did not restart it (`systemctl enable --now` does not restart an active service). It now stops DLLM first, copies
  atomically and restarts the service (Linux `restart`, Windows `/End` + `/Run`).
- Terminal wizard menus run together on a single line and half-translated; questions (`input`) were not translated
  and `[s/N]` came out in English as `[y/N]` only halfway. The `$3`… expressions of pattern translations.
- A node with DLLM older than 0.19 said "run DLLM from source": it now explains that it must be
  updated once with the installer.

## [0.19.0] - 2026-11-28

### Added
- **Update DLLM on the nodes from the orchestrator** (Nodes → *Update DLLM* or *⬆ Update DLLM on the nodes*):
  the orchestrator sends its signed `dllm.pyz` (HMAC + sha256); the node tests it before replacing, saves
  `dllm.pyz.bak`, restarts and rolls back on its own to the previous one if the new one does not hold up; *↩ Previous DLLM* manually.
  It can be disabled on the node (`--no-dllm-update`) or per node in the dashboard. Each node's DLLM version is shown on its
  card.

### Fixed
- The command to update llama.cpp on a node was logged as failed ("HTTP 202") even though the node accepted it: the agent's
  2xx responses are now treated as successful.

## [0.18.0] - 2026-11-28

### Added
- **Deployment templates** (Models → Templates): save a way of loading (model, context, target, pinned,
  where to run with sliders and priorities), deploy it with one click, pass it to the form or delete it.
  `dllm template list|apply|delete`, API `/api/templates*` (`models` permission); `templates.json` is included in backups.

## [0.17.1] - 2026-11-28

### Changed
- **All GPUs first, then RAM**: with several nodes with GPU and RAM, placement fills GPU1 + GPU2 + … before
  RAM1 + RAM2 + … (VRAM is always faster), also on large farms (greedy placement in the same order). Per-node
  priority still takes precedence, and tier 3 links are only used if it does not fit without them.

## [0.17.0] - 2026-11-28

### Added
- **GPU + RAM of the same node**: if a model does not fit in a node's VRAM, the rest goes first to that node's RAM
  (same machine, a single network hop, one `rpc-server -d <GPU>,CPU`) and only what does not fit goes to the next node. On the
  orchestrator itself, direct with `-ngl` and the rest in its RAM. The plan shows what it takes from each machine (GPU / RAM / CPU).
  Requires an `rpc-server` with several devices (the agent detects it; otherwise, GPU only).
- **Per-node priority** (0-10, Nodes → Configure, or per model in "Choose nodes"): nodes with priority are filled
  first. Node settings *Also use its RAM* and *Maximum RAM for models*.
- **Where to run → Choose nodes**: **GPU + RAM** option, per-node VRAM and RAM sliders and priority.

### Fixed
- The plan said "does not fit" with plenty of free RAM in the cluster because a GPU node only contributed its VRAM.
- Untranslated "cores" and "simulated" texts in Resources.
## [0.16.1] - 2026-11-28

### Fixed
- **Half-translated texts in Spanish with the interface in English** (e.g. «nodo vAI2 back online», «descarga queued»,
  «reclamando…», «informativos», «todos» in the Logs filters): phrases with values are now translated as complete
  templates (`dllm/i18n/en.tpl.json`) in the panel, the terminal and the API, and the language test detects those that
  would be left half-translated.

## [0.16.0] - 2026-11-28

### Added
- **Hot reload**: **Save and reload** button in the model parameters, **⟳ Reload** in the loaded models list and
  `POST /api/reload`. In-flight requests finish before unloading (up to 120 s), new ones wait in a queue instead of
  failing or going to another model, and the model comes back with the same nodes and the new settings.

## [0.15.0] - 2026-11-28

### Added
- **Optional HTTPS** for the panel, the API and the Ollama API (TLS ≥ 1.2): `dllm tls enable` (self-signed with openssl in
  `~/.dllm/tls/`, key 600) or your own `--cert/--key`; `dllm tls status|disable`; options `dllm up --tls-self-signed`
  and `--tls-cert/--tls-key`. Same port for HTTP and HTTPS: from the network only HTTPS (HTTP → 301), from the local
  machine HTTP keeps working. `Secure` cookie over HTTPS. SHA-256 fingerprint at startup and in System → HTTPS.

## [0.14.0] - 2026-11-28

### Added
- **Scheduled, always-encrypted backups** (System → Scheduled backups): every N hours into the chosen folder (e.g. a NAS),
  files 600, retention of the last N (only deletes `dllm-auto-*.dllmbak`), *Back up now* button. The password is stored
  in `backup_schedule.json` (600) and never leaves through the API. Successes and failures in Logs and alerts. API
  `GET|POST /api/backup/schedule` and `POST /api/backup/schedule/run`.

## [0.13.0] - 2026-11-28

### Added
- **Webhook alerts** (System → Alerts): the chosen events (by minimum level and type) are sent as HTTP POST signed with
  HMAC-SHA256 (`X-DLLM-Signature`, `X-DLLM-Timestamp`), in generic JSON, Slack/Mattermost or Discord format. *Test*
  button, pause, regenerate secret; background delivery with retries, without following redirects, max. 30 events/min
  per webhook. Configuration in `webhooks.json` (600), included in backups.

## [0.12.0] - 2026-11-28

### Added
- **Per-API-key request limit** (requests per minute, sliding window): the panel, `/v1` and the Ollama API respond
  429 with `Retry-After` when it is exceeded. *Limit* button in Users → API keys, `"rpm"` on creation and
  `POST /api/keys/limit`.
- **Configurable login lockout** (attempts, window, duration) in Users and `POST /api/users/security`;
  besides the IP, it blocks the username when the attempt comes from the network (never from the orchestrator itself).

## [0.11.0] - 2026-11-27

### Added
- **Audit log**: every administration action (every `POST` to `/api/*`, join code lookups,
  logins and logouts, including rejected ones 401/403/429) with time, user, credential (session, API key,
  local token), IP, action, parameters and result. Dedicated `audit.jsonl` file (600, append-only, rotates 5 MiB × 5),
  without secrets (passwords, keys, tokens, passphrases and backup contents → `***`).
- **Audit** section in Logs (filters by user, text and rejected only) and `GET /api/audit`, with the `audit`
  permission.

### Fixed
- `/api/login` and `/api/me/*` return 400 (not 500) if the JSON body is not an object.

## [0.10.0] - 2026-11-26

### Added
- **Users, groups and roles** in the panel: login always required (also locally), per-route permissions (`view`, `chat`,
  `models`, `nodes`, `system`, `users`, `audit`), editable predefined roles (*administrator, operator, user, viewer*),
  groups with roles and users in groups; **👥 Users** tab and **👤** menu (change password, my API keys, sign out).
  `admin` cannot be deleted or lose the administrator role.
- **Administrator password in the installer** (and `DLLM_ADMIN_PASSWORD` for unattended installs); empty = `admin`/`admin`
  with a warning at every login. When reinstalling, empty keeps the current one.
- **Per-user API keys** with their permissions (SHA-256 hash, shown once, revocable); the previous API key becomes
  `admin`. `/v1` and the Ollama API still need no key from the local machine; from the network they require a key with `chat`.
- Local token for the terminal (`~/.dllm/local.token`), 5-minute lockout after 5 failed logins per IP, logins in
  Logs, users included in backups.

### Changed
- The «for other machines» link no longer carries the API key (`#key=`): you sign in with username and password.

## [0.9.1] - 2026-11-26

### Changed (performance)
- **Useful prompt cache in conversations**: the injected date and time changed the start of the prompt every minute and
  prevented llama.cpp from reusing the cache (the whole conversation was reprocessed on every turn). Now the system message
  carries only the date and the time goes at the end of the last user message; requests carry `cache_prompt: true`.
  The date/time text follows the server language (English by default).

### Added
- Per-model setting **Reuse prompt cache** (`cache_reuse` → `--cache-reuse`).
- **Speculative decoding**: settings `draft_model`, `draft_max`, `draft_min` (`-md`, `--draft-max`, `--draft-min`);
  the draft runs on the orchestrator's CPU. Not tested with real models.

## [0.9.0] - 2026-11-26

### Added
- **Ollama-compatible API** on port 11434 (`--ollama-port`, `0` = disabled): `/api/tags`, `/api/ps`,
  `/api/show`, `/api/version`, `/api/chat`, `/api/generate`, `/api/embed`, `/api/embeddings` and `/api/pull`, translated to the
  `/v1` proxy (same routing, parameters, queue and metrics), with NDJSON streaming, images, `format` and tools.
  Same security rules as the panel (API key outside loopback, origin checked). **Connect → Ollama** tab.
  Tested with simulated binaries; not tested with real Ollama clients.

## [0.8.3] - 2026-11-26

### Documentation
- **Documentation in English by default with a Spanish version**: `README.md` (English) + `README.es.md`; `docs/`
  (ARCHITECTURE, DEVELOPMENT, INSTALLATION, INTEGRATIONS, ROADMAP, SECURITY, TROUBLESHOOTING, USAGE) + `docs/es/` with the
  documents in Spanish, linked to each other. The package includes `README-INSTALL.md` in addition to `LEEME-INSTALAR.md`.
  `tests/test_docs.py` checks the pairs and that relative links exist.

## [0.8.2] - 2026-11-26

### Fixed
- Monitor showed «No models loaded» on all nodes: telemetry did not include each node's models
  (Nodes did). Now `/api/telemetry` (also with `?since=`) carries `nodes[].models`.
- `force_rmtree` did not delete read-only folders when not root (Linux/macOS): it now also restores the permission of the
  parent folder. Tested as an unprivileged user.
- Portable tests: test processes are terminated with `taskkill /T` on Windows (`os.killpg`/`SIGKILL` do not exist) and those
  using simulated shell binaries are skipped there. Not tested on Windows or macOS.

## [0.8.1] - 2026-11-26

### Added
- Server and terminal messages in English by default: the terminal (`dllm …`, text wizard, service)
  translates its output and help; `dllm --lang es …`, `DLLM_LANG` or `lang` in `config.json` (the installer saves the chosen
  language). API errors come in the client's language (`X-DLLM-Lang`, sent by the panel, or `?lang=`); server
  events are shown translated in the panel. The dictionary also covers the texts in the Python code.

## [0.8.0] - 2026-11-26

### Added
- **Interface in English by default with a Spanish (Spain) option**: panel, installer and uninstaller translated, language
  selector in the header (remembered; `?lang=es|en`). Dictionary `dllm/i18n/en.json` + expressions for texts with
  values; `scripts/i18n_extract.py` and `tests/test_i18n.py` ensure that no visible text is left untranslated.
- Pending for upcoming versions: server-generated messages (events, errors, terminal) and the
  documentation in English.

## [0.7.10] - 2026-11-26

### Added
- One-command installation for all systems: `scripts/install.sh` (Linux: apt/dnf/yum/pacman/zypper/apk, and
  macOS with brew) and `scripts/install.ps1` (Windows PowerShell 5.1/7, Python via winget). They download the code without git,
  build the package and open the wizard; messages in English or Spanish depending on the system (`DLLM_LANG`).
  `instalar-ubuntu.sh` redirects to the new script.

## [0.7.9] - 2026-11-26

### Added
- Join code visible in the panel: Nodes → **🔑 Join code** (hidden by default, show/copy) and
  `GET /api/join-code`. Only served to clients on the local machine (it carries the cluster secret; the front-ends' API key
  is not enough) and every lookup is recorded in Logs. In the terminal: `dllm join-code`.

## [0.7.8] - 2026-11-26

### Changed
- CI (`tests`) is now manual only: it no longer runs on push or on pull requests. Its badge is removed from the README.

### Documentation
- Panel screenshots redone with DLLM's current interface (simulated data).
- Review of obsolete or incorrect texts: package status and how to obtain it, panel tabs, *Configure* button,
  routing by `model`, malformed tables, limits and roadmap.

## [0.7.7] - 2026-11-25

### Changed (performance)
- Incremental telemetry: `GET /api/telemetry?since=<t>` returns only the new samples; the panel accumulates the
  history in the browser (before, it received 150 samples per node every 2 s).
- Panel served compressed (gzip, ~90 KB → ~20 KB) with ETag and 304 revalidation; the management API compresses large
  JSON responses if the client accepts it. The `/v1` API is untouched (no added latency).
- The panel stops querying the orchestrator while its tab is hidden and refreshes when you return.
- Agents with an NVIDIA GPU: a single persistent `nvidia-smi -lms` instead of launching the program every 2 s (with automatic
  fallback to one-shot queries if it fails); executable lookup in the PATH is cached.

## [0.7.6] - 2026-11-25

### Added
- Download history can be cleared: ✕ per finished download and **Clear history** (Models → Downloads),
  `POST /api/downloads/clear` (optional `{"id"}`). It does not touch models, resumable `.part` files or active downloads.

## [0.7.5] - 2026-11-25

### Fixed
- A node with a GPU that `nvidia-smi` saw but that the installed `rpc-server` (CPU-only llama.cpp) did not offer appeared as
  «GPU with VRAM» in Nodes and as «no GPU» in Monitor, and the split counted VRAM that could not be used. Now the node
  advertises itself as CPU/RAM (unless an explicit `--backend gpu`), shows the warning «there is a GPU but llama.cpp is not using it:
  update llama.cpp with CUDA/Vulkan», Monitor shows the machine's GPU even if it is not lent, and the agent
  re-detects devices every minute (new GPU, updated driver or llama.cpp) without restarting.

## [0.7.4] - 2026-11-25

### Added
- `LICENSE` file with the official text of the GNU AGPL v3 (the package already includes it).

## [0.7.3] - 2026-11-25

### Fixed
- `instalar-ubuntu.sh`: no longer aborts when no terminal (`/dev/tty`) is available, e.g. in runs without a TTY.

## [0.7.2] - 2026-11-25

### Changed
- Public repository: installation on Ubuntu is `bash <(curl -fsSL …/instalar-ubuntu.sh)` without a token (the token remains
  an option if it becomes private again). Installation documentation updated.

## [0.7.1] - 2026-11-25

### Added
- `scripts/instalar-ubuntu.sh`: single-command installation on Ubuntu/Debian (dependencies, download with `GH_TOKEN`
  if the repo is private, package and wizard; automatic `--tui` without a desktop).

## [0.7.0] - 2026-11-24

### Added
- **Uninstaller separate from the installer**: `Uninstall-DLLM`/`uninstall.sh`/`dllm uninstall --gui` open their own
  page with three levels (stop / remove DLLM and configuration / everything), a detailed plan and an **optional, encryptable
  prior backup** of the configuration (if it fails, nothing is uninstalled). The installer no longer includes uninstall controls.
- **Restore from a backup in the installer** (`restore` in the installation, `POST /api/restore/preview`): recovers
  secret, API key, settings and nodes on a new machine while keeping local name and paths. Installer with
  role cards, labeled stages and an «already installed» notice.
- **Full backup** (`dllm backup`, System tab, `/api/backup/*`): a single encryptable `.dllmbak` file with
  secret, API key, model/node settings, nodes added by IP, HF token and model inventory for re-downloading;
  preview, automatic backup before restoring and model re-download.
- **Direct local GPU**: a model that fits on the local GPU is launched without RPC or tunnel and leaves the other nodes free.
  Configurable at three levels: per model (`local_gpu` = auto/on/off), per host (`direct_local` in Nodes → Configure) and global
  (`--no-direct-local`); `on` forces it and fails with the reason if it is not possible.
- **Tool-ready (function calling)**: automatic `--jinja` according to the model's template, `tools` setting,
  capabilities in `/v1/models`, **Connect** tab (URL, key, snippets for AnythingLLM/Open WebUI/curl/Python) and
  `POST /api/tools/test`. DLLM does not execute the tools.
- **Node administration from the panel** (Nodes): *Add by IP* (if it already speaks with the cluster secret it is
  registered; if it is free it starts pairing), *Scan the network* (scans a private range, by default the orchestrator's /24,
  and classifies the agents: free, already in the cluster or paired), *Measure the network* (each node separately and
  then **all at once** to see how much the shared link drops) and *Remove* nodes (e.g. with an old IP; their announcements are
  ignored for 10 min; not possible if a model uses it). Each node shows **which models it has loaded**
  (GPU/CPU, GiB). API: `POST /api/nodes/add`, `GET|POST /api/nodes/scan`, `GET|POST /api/nodes/bench`,
  `POST /api/nodes/forget`; `/api/pair/claim` accepts `port`.
- **Forced mode for slow networks**: a node below the minimum (800 Mbps) can still be used, asking for
  confirmation (`allow_slow` + `confirm` in `/api/node/settings`); the plan warns about it. Intended for testing.
- **Node installation with the orchestrator's IP** (`--orch-ip`, field in the wizard): a node without a code
  announces itself directly to that orchestrator instead of by broadcast.
- **Advanced mode** in the header: the interface shows the essentials and the switch reveals the technical parameters
  (split, cache, sampling, versions…). Refreshed look (cards, icons, model chips).
- **Real cause when an `rpc-server` dies**: the agent saves the exit code and the relevant lines before relaunching it
  (log and `rpc_last_exit` in `/info`) and the orchestrator shows them in *Events* and in `last_crash.rpc` when
  `llama-server` goes down. Before, you only saw «Remote RPC server crashed» without knowing why.

### Added
- **Models panel redone**: *Cluster resources* (total, reserved and free VRAM, RAM and cores, per node),
  *Load or simulate* with **choice of nodes and GPU/CPU per model** (the simulation shows in the resources what it
  would consume, without loading) and *Models in memory* with where each one runs, usage and performance. New `targets` in
  `/api/plan` and `/api/load`, `GET /api/resources`, and the agent launches a model's `rpc-server` on the node's CPU
  (`device` in `/rpc/start`) to leave the GPU to others.
- **Logs tab** (formerly Events): level, model and node, filters and search, last failure with its cause (also from the
  `rpc-server`); `GET /api/events`; saved in `events.jsonl`. Node joins/drops, 5xx or rejected requests and
  cancellations are recorded.
- **Per-model and per-node metrics** (requests, errors, mean/p95 latency, tok/s, recoveries, rpc-server restarts)
  in the panel and in `/metrics`.

### Fixed
- **A model in error or loading could not be removed**: there is now *Cancel* (without waiting for the load to finish) and
  *Remove* in any state.

### Improved
- «Does not fit» now states how much memory is free on **each node** and why any were excluded (before only the total, which
  with another model already loaded came out as «0.0 GiB»).
- The `llama-server` crash report always includes its last lines, in addition to those that look like an error (with
  Gemma 4 31B only a harmless startup warning came out and the real reason was lost).

### Changed
- **Thorough uninstaller**: closes all DLLM processes (agent, orchestrator, `llama-server`, `rpc-server`;
  repeats until none is left and warns about those that will not close), deletes folders with retries and read-only
  files, and removes leftovers of the previous version (scheduled task, service, shortcuts, firewall
  rules, processes and folders; models are not touched). New module `dllm/cleanup.py`.

### Fixed
- **The wizard explains why it is not using CUDA** when it detects an NVIDIA GPU (e.g. a driver that only supports CUDA < 12.4
  or `nvidia-smi` without a CUDA version, typical in a VM with an old driver) instead of silently choosing Vulkan.
- **The agent opens its HTTP port before announcing itself**: if another process holds it (e.g. an agent from a previous
  installation that is still running) it exits with a clear message, instead of announcing itself as «waiting to join» while the
  other process answers «this node is already paired» when it is claimed.
- **Installer on Windows with Smart App Control**: `[WinError 4551]` (and 1260) when launching llama.cpp is
  recognized as a policy block and the wizard stops with the explanation, instead of trying another backend (CPU
  is also blocked and left an unusable orchestrator).

### Documentation
- README: real status (2-machine Windows cluster tested with real llama.cpp), known problem with images in
  large split models, multiple models and topology; installation on Ubuntu from GitHub (`docs/INSTALACION.md`).
- `LEEME-INSTALAR.md`: Linux with NVIDIA uses the official CUDA package (it used to say Vulkan). Roadmap up to date.

## [0.6.0] - 2026-11-15

### Changed (breaking)
- **The project adopts the name DLLM (Distributed LLM)**: package `dllm/`, command `dllm`, `dllm.pyz`, folder `~/.dllm`,
  variables `DLLM_*`, metrics `dllm_*`, service `dllm-agent`, launchers `*-DLLM.*`, join code `DLLM1-…`,
  headers `DLLM-*` and the markers of the pairing and handshake protocols. Repository: `dasehe/dllm`.
- **No compatibility with 0.5.x**: you must uninstall the previous version, reinstall DLLM on all machines and pair the
  nodes again. Models and llama.cpp from the old folder can be moved to `~/DLLM` (or use `--bin-dir`).

## [0.5.1] - 2026-11-15

### Fixed
- **The cause of a `llama-server` crash is no longer lost**: before, only «llama-server exited» was logged and its log
  was deleted on relaunch. Now *Events* shows the exit code and the relevant lines (`GGML_ASSERT`, error,
  out of memory…), and `/api/state` includes `last_crash` with the time, the code and those lines.

## [0.5.0] - 2026-11-15

### Added
- **Network-topology-aware split (Phase 1 of 0.5.0)**: each node gets a *tier* according to its link with the
  orchestrator: 0 same machine · 1 fast LAN (≥ 2 Gbps and RTT < 1 ms) · 2 LAN (RTT ≤ 10 ms) · 3 Wi-Fi/VPN/WAN
  (RTT > 10 ms). Among the splits that fit, the planner picks the one with the lowest maximum tier, then the fewest
  network hops and then the lowest estimated time per token. A tier 3 node is only used if the model does not fit
  without it, and then the plan warns about it. GPUs on the orchestrator's own machine (tier 0) do not count as hops.
- **Link probe over the authenticated channel**: before planning, the orchestrator measures RTT and bandwidth (4 MiB
  blocks) through the agent's proxy port with the same mutual HMAC handshake as the tunnel, in «probe» mode. If the
  agent is older, it uses the usual HTTP bench (`via: http`).
- The panel shows the tier (`T0`–`T3`) next to Mbps and ms in *Nodes*; the plan includes `tier`, `max_tier` and `unused`.

- **Model slots and memory ledger (Phase 2 of 0.5.0, foundation)**: the orchestrator can have several models loaded at
  once, each in a *slot* with its own `llama-server` and, on each node, its own `rpc-server` and its own authenticated
  channel (the slot number travels in the HMAC handshake label: same port and same firewall rules;
  slot 0 is compatible with 0.4.x agents). The *VRAM Ledger* (`dllm/ledger.py`) subtracts from each node's contribution what
  the other slots reserve before planning. `POST /api/load` and `/api/unload` accept `slot` (number or `"new"`) and
  `pinned`; `/api/state` includes `slots` and `ledger`.
- **Per-model L7 router (Phase 3 of 0.5.0)**: `/v1/*` picks the slot by the request's `model` field (JSON or
  multipart form; full name, file name or without `.gguf`) and by the capability the route requires
  (`chat`, `embeddings`; `image`, `video`, `stt`, `tts` reserved). SSE and binary responses pass through without buffering.
  An unknown or missing name is still served by the main model. `GET /v1/models` lists the loaded models.
- **On-demand loading with LRU** (`--on-demand`, disabled by default): if `model` is a `.gguf` in the models folder
  and is not loaded, it is loaded into a new slot before forwarding the request; if memory is short, unpinned slots
  (`pinned: false`) with no requests in flight are evicted by LRU. Pinned ones are never evicted.
- **`EngineDriver`** (`dllm/engine.py`): the slot no longer assumes `llama-server`. `LlamaCppDriver` implements
  `build_command`, `healthcheck`, `estimate_vram`, `supported_endpoints` and `default_placement`; adding an engine is
  registering another driver. New model settings: `embeddings` (launches with `--embeddings`), `placement`
  (`auto`/`split`/`node`: an embeddings model is pinned to a single node by default) and `engine`.
- `dllm load --slot N|new --on-demand`.
- **Panel**: in *Models*, a target selector (main model or new slot) and a *Pin* checkbox; table of loaded
  models (status, free/busy usage, policy, nodes, port) with reserved memory; and the device, split and
  embeddings mode settings in each model's parameters.
- **VRAM + RAM memory ledger**: two dimensions per node. On GPU nodes the contribution is VRAM and an I/O buffer in RAM is
  also reserved; on CPU-only nodes the contribution is RAM. The orchestrator's machine appears as `@host`. Configurable
  safety margins: `--vram-safety-mb` (256) and `--ram-safety-mb` (1024); the real free RAM (`MemAvailable`,
  `vm_stat`, `GlobalMemoryStatusEx`) acts as a cap.
- **Per-model `device_policy`**: `auto` (as before), `gpu_strict` (GPU nodes only; if it does not fit, a clean
  error), `cpu_only` (`-ngl 0`: the model runs entirely in the orchestrator's RAM and uses no VRAM, intended for
  embeddings or other pinned auxiliaries) and `gpu_with_cpu_fallback` (all on GPU if it fits; otherwise, the layers that fit
  with `-ngl N` and the rest in the orchestrator's RAM; if not even one fits, `-ngl 0`).
- **IDLE/BUSY states and a queue with backpressure**: each slot counts its in-flight requests (`active_requests`) and only
  unpinned ones with no requests are evicted by LRU. If memory is occupied by models in use, the request waits in
  a bounded queue (`--queue-timeout`, 30 s) and, when the deadline passes, gets `429` with `Retry-After`. If the model does not fit
  even after discounting everything unpinned, `503` **before** launching any process and without evicting anything. Errors use the
  OpenAI format.
- The slots' `llama-server`s listen on `127.0.0.1:18081…` (the first free port in the range).
- `dllm up --allow-ip IP`: the orchestrator only accepts requests from those IPs (in addition to loopback).
- `EngineDriver.estimate_memory()` returns the VRAM and RAM it needs according to the policy.

### Changed
- Before, nodes were filled by memory bandwidth; now a slow but close node can be preferred over a fast
  but distant one, and a single large node over several small ones.
- CPU-only nodes now reserve in the ledger's RAM dimension (the split is the same).
- With a single model the behavior does not change (slot 0, without `--on-demand`).
- `min_mbps` (800 by default) remains a hard minimum: a slow Wi-Fi is excluded, it is not tier 3.

## [0.4.0] - 2026-11-15

### Added
- **Join nodes without a code**: a node installed without a join code appears in the orchestrator's panel (*Nodes →
  Machines waiting to join*). When it is claimed, the panel and the node show the same 6-digit verification code;
  when it is accepted on the node (wizard or `dllm pair`), it receives the encrypted secret (Diffie-Hellman + HMAC-SHA256) and joins
  without restarting. With a join code everything stays the same.
- **Backends for all systems**: prebuilt CUDA also on Linux (x64 and ARM64), ROCm and SYCL on Windows and
  Linux, Vulkan ARM64. The highest CUDA version the driver supports is chosen and, with *auto*, if a backend fails the next
  one is tried (CUDA → Vulkan → CPU). The wizard explains each option.
- **`dllm open` and the «DLLM» shortcut** (desktop and Start menu on Windows; applications menu on Linux):
  starts DLLM if it is stopped, opens the panel and hides the console; if the browser is closed with DLLM running, the
  console reappears so you can reopen it or stop it. The wizard also hides its console while it is open.
  `Open-DLLM.bat` in the package.
- **Server date and time for the model** (per-model parameter, on by default: date and time, date only
  or nothing), also when the client brings its own system prompt.
- «For other machines» link (`…/#key=…`) in the wizard and in the panel's *API key* button: opens the panel from another
  machine without typing the key.

### Changed
- The panel **does not ask for an API key from the local machine** (127.0.0.1). From the network it is still mandatory if exposed.
- `POST` requests to the panel with an `Origin` from another site are rejected (anti-CSRF / DNS rebinding).

### Fixed
- Inflated latency measured between machines (~40 ms in the first real test): HTTP responses went out in two sends and
  the second waited for the other machine's delayed ACK. Now with `TCP_NODELAY`. It affected the panel's «ms» and the
  tokens/s estimate, not the inference tunnel (which already used it). Pending confirmation on the real network.

## [0.3.7] - 2026-11-14

First real test: Gemma 4 31B split between an RX 7600 XT and an RTX 3060 (Windows, Vulkan).

### Fixed
- **Maximum context**: the KV cache was computed as if all layers stored the whole context. Now sliding-window
  attention (per-layer pattern from the GGUF, or the known one for Gemma 2/3 and Cohere 2), per-layer KV heads
  and dimensions, and layers with shared cache are taken into account. With Gemma 4 31B and 22 GiB: from ~2,800 to ~32,000
  tokens (f16) or ~74,000 (q8_0). Validated against the model's published configuration, not its GGUF.
- Windows: CMD windows are no longer opened when launching `rpc-server`, `llama-server`, `nvidia-smi`, etc.
- Windows: the monitor did not show usage or VRAM of AMD/Intel GPUs (the PDH return code was read as signed).
- *llama.cpp* column with «?»: `llama-server --version` can take more than 15 s on Windows when loading the backends;
  it now waits up to 60 s and, if it does not respond, the version is taken from the folder name. Versions are compared
  by number (`b12387`).

## [0.3.6] - 2026-11-14

### Added
- **DLLM folder** selectable in the wizard (default `~/DLLM`, for all roles): llama.cpp (`llama.cpp/`) and the models
  (`models/`) are installed there, including llama.cpp updates requested by the orchestrator. Configuration and secret
  stay in `~/.dllm`. When reinstalling over a previous version, the models folder that already existed is
  proposed and the models stay where they are. Options `--install-dir` and `--models-dir`.
- **Automatic firewall on Windows**: rules `DLLM-agente`, `DLLM-beacon` and `DLLM-API` limited to the Python
  executable, the required ports and the orchestrator's IP or the local subnet, with a single administrator
  confirmation. They are removed on uninstall. `--no-firewall` to do it manually. Linux/macOS: the commands are shown.
- **Uninstaller** for agent, orchestrator or both: `Uninstall-DLLM.bat`, `Uninstall-DLLM.command` and
  `uninstall.sh` in the package, *Uninstall* button in the wizard (option 4 in the terminal) and
  `dllm uninstall [--purge] [--models] [--interactive]`. Models are only deleted if requested and if they are in the
  DLLM folder.

### Changed
- In the *Both* role the agent listens only on `127.0.0.1` (before, on all interfaces even though it only accepted the
  local machine): it needs no firewall rules and does not trigger the Defender warning.

## [0.3.5] - 2026-11-14

### Fixed
- Installation: «rpc-server does not start: … unknown argument: --version». llama.cpp's RPC server does not support
  `--version`; it is now checked with `--help` (which also loads the backends) and its build is read from the
  `llama-server` that comes in the same package. Tested only with simulated binaries that imitate the real behavior.

## [0.3.4] - 2026-11-14

### Fixed
- Windows: if **Smart App Control** blocks llama.cpp's unsigned DLLs,
  installation no longer hangs on a «this app is not designed to run on Windows» dialog with the error
  «timed out»: the failure is detected (code `0xc0e90002`) and how to disable it is explained. The same for
  `rpc-server` in the agent, and for other load blocks (missing DLL, wrong architecture).
- `dllm doctor` warns if Smart App Control is active or in evaluation mode.

## [0.3.3] - 2026-11-14

### Fixed
- Installation: «the downloaded package does not contain llama-server and rpc-server». llama.cpp renamed the RPC server to
  `ggml-rpc-server`; both names are now accepted (installer, agent, wizard, `dllm doctor`) and
  `build-llamacpp.sh` builds the new target (with the old one as a fallback).
- Windows: the wizard's folder picker opened behind the browser. Now it opens in front and with focus.
  The initial path is passed to the dialog by an environment variable, not inside the PowerShell script.

## [0.3.2] - 2026-11-14

### Fixed
- Installation: «no llama.cpp builds found». Since `v1.0.0`, llama.cpp publishes its `bNNNN` builds
  as *pre-release* and 0.3.1 discarded them. They are now accepted (drafts are still ignored).

## [0.3.1] - 2026-11-14

### Fixed
- **llama.cpp installation:** llama.cpp's «Latest» release is no longer used, as it is now `v1.0.0` and has no
  binaries. The most recent `bNNNN` build that publishes all the usual packages (Windows
  CPU/Vulkan/CUDA, Linux, macOS) is chosen, so that any node finds its own in the same version as the orchestrator.
  Before, a Windows node with Vulkan could fail with «this release does not include the Vulkan backend for Windows».
- If a node receives a version without its package, the error explains what to do (update the orchestrator and use its new
  join code).

### Added
- **Models folder picker** in the wizard: native system dialog (Windows, macOS, zenity/kdialog or Tk
  on Linux) or, without a desktop, a folder browser on the page itself (navigate, Windows drives, create
  folder). It shows the free disk space. The folder is created on install if it does not exist.

## [0.3.0] - 2026-11-14

### Added
- **GNU AGPL-3.0-or-later** license with additional attribution terms for the original author (`NOTICE`,
  section 7.b and 7.c), `AUTHORS.md` and `CONTRIBUTING.md` (contributions with DCO, no CLA).
- Legal notices and a link to the source code in the web panel, the wizard, `dllm --version` and the
  orchestrator log (AGPL 5.d and 13). SPDX headers in all code files.
- The distributable package includes `LICENSE`, `NOTICE` and `AUTHORS.md`.
- **Management of what each node contributes** (memory and threads): *automatic* mode (adjusted by the orchestrator from the panel,
  with a recommended value) or *manual* (set on the node itself, read-only in the panel). Percentage of the machine or
  exact values; threads are applied to `rpc-server -t`. New step in the wizard, options
  `--share/--threads/--limits-mode`, **Adjust** button in the panel and `POST /api/node/limits`. Changes are saved
  on the node.
- **Maximum context**: the split computes the largest context that fits in the nodes' memory (capped at the model's
  training context), shows it with a *Use* button and warns if more than the model supports is requested.

- **Model management in the panel**: search and download from **Hugging Face** (including split files and gated
  models via token), download from the **Ollama** registry (with its default parameters) and
  import from a **local Ollama installation**. Queue with progress, cancellation, resume, space check
  and sha256 + GGUF verification. Delete models.
- **Per-model parameters** (temperature, top-p/k, min-p, repetition penalty, max tokens, stops, system
  prompt, context on load), applied to all requests without overriding the client's values.
- **Multimodal models (vision/audio)**: the `mmproj` projector is downloaded together with the model (HF and Ollama), detected
  in the model's folder and enabled on load (`--mmproj`, on the orchestrator's CPU). The panel chat allows
  attaching an image or audio.

- **Self-configuring agent**: detects its devices by asking llama.cpp (NVIDIA, AMD, Intel, Apple),
  lends the GPU with the most memory (`rpc-server -d`, selectable with `--device`) and reports its real VRAM. The wizard
  shows the detected GPU and the panel shows each node's device.
- **llama.cpp synchronization**: the orchestrator asks nodes with a different build to install its own
  (`POST /llama/install`, official package with sha256). Can be disabled with `--no-auto-update` / `--no-auto-sync`.
- **The orchestrator uses only remote devices** (`--device` from `--list-devices`): its own GPU does not
  enter the split, so the *Both* role works on a PC with a GPU.

- **Real-time monitor** (new panel tab): per node, GPU usage, VRAM, power draw and limit, temperature,
  fan, clock, CPU, RAM and RPC traffic with charts; for the cluster, tokens/s (read from llama-server's `/metrics`),
  in-flight requests and total VRAM. Dependency-free sources: `nvidia-smi`, amdgpu sysfs,
  Windows WDDM counters (PDH, language-independent) and `ioreg`. API `GET /api/telemetry`.
- **Per-node settings in the orchestrator**: enable/disable, fixed layers and bandwidth (`POST /api/node/settings`);
  device to lend selectable from the panel.
- **Per-model load parameters**: K/V cache type (`q8_0`, `q4_0`…), flash attention, batches, simultaneous
  requests and RoPE, applied to `llama-server`; the split computes memory with the chosen cache type.
  New generation parameters: typical-p, presence and frequency penalties, seed.
- **Panel redesigned with tabs** (Monitor, Nodes, Models, Chat, Events); chat with conversation history.

### Changed
- When a node drops, the state changes to `RECOVERING` at the very moment of detection (before, `READY` could be seen
  with the old split for a moment).
- On GPU nodes, the recommended memory value is the free VRAM minus the reserve (before, 75 % of the total).
- A node's `--mem-gb` can no longer exceed its total memory minus the reserve (it is clamped and reported).
- The panel escapes node names and exclusion reasons when displaying them.

## [0.2.1] - 2026-11-11

First version published on GitHub.

### Added
- Complete documentation in `docs/`: installation, usage, architecture, security, troubleshooting and development.
- CI on GitHub Actions (Linux, macOS, Windows · Python 3.9 and 3.13) and automatic release publishing on tagging.
- *Orchestrator address for the nodes* option (`--advertise-host`) in the wizard and in `dllm join-code`, for
  clusters over WireGuard/VPN or with several interfaces.

### Fixed
- Windows launcher: the answer «n» to «Install Python?» was ignored.
- *Both* role: the local agent announced itself by broadcast and appeared duplicated as a down node.
- Agent, orchestrator and wizard took up to ~35 s to start responding on macOS (and intermittently on
  Linux) because of the reverse DNS lookup done by Python's HTTP server at startup.
- Tests portable to Windows and macOS.

## [0.2.0] - 2026-11-04

### Added
- Single package for all machines (`dllm.pyz` + launchers for Windows, macOS and Linux).
- Installation wizard in the browser and in the terminal: orchestrator, node or both.
- `DLLM1-…` join code (secret, orchestrator address and llama.cpp build).
- Download of official llama.cpp per platform/backend with sha256 verification and safe extraction.
- User autostart: systemd, launchd, scheduled task.
- Commands `setup`, `run`, `join-code`, `doctor`, `uninstall`.

## [0.1.0] - 2026-11-04

### Added
- Node agent with `rpc-server` on loopback only and a proxy with HMAC handshake.
- Orchestrator: discovery via signed beacons, network benchmark, scheduler, `llama-server` over tunnels,
  OpenAI-compatible API, recovery from failures, Prometheus metrics and web panel.
