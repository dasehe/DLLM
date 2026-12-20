# Cooling on Windows: research and plan

**Status: researched on the lab's Windows 11 virtual machines; the LibreHardwareMonitor bridge (W1, with control) is implemented since 0.49.60 and still to be confirmed on real hardware.** What Windows allows, what needs help from outside DLLM, the measured results and a plan in steps. Items marked *to verify* come from secondary
sources and have not been checked on real hardware. Sources at the end.

## The short answer

Windows has **no standard interface for fans or for the CPU and board sensors** (Linux has `hwmon`). Reading them needs either a **kernel driver** or the **maker's own SDK**. DLLM follows a rule of
standard library only and no drivers of its own, so on Windows it will work as an **integrator**: it reads what Windows gives natively, and it **imports** what a monitoring tool already collects, and it only
moves fans where a documented vendor API exists. That gives three levels of support:

| What | Works without installing anything else | With a monitoring tool installed | Control (moving fans) |
|---|---|---|---|
| NVIDIA GPU (temperature, fan %, limits) | yes: `nvidia-smi` (already read since 0.49.57) | – | to verify: NVML `nvmlDeviceSetFanSpeed_v2` on Windows; otherwise NVAPI (undocumented cooler calls) |
| AMD GPU | partly (see below) | yes | ADL / ADLX (documented by AMD) |
| Disks (SATA, NVMe) | yes: `Get-StorageReliabilityCounter` gives `Temperature` and `TemperatureMax` | – | no (disks have no fan) |
| CPU package, cores | no reliable source | yes (LibreHardwareMonitor, HWiNFO) | – |
| Case and CPU fans, board sensors | no | yes (LibreHardwareMonitor, HWiNFO, FanControl) | only through a third-party tool |
| ACPI thermal zones | yes, but low value | – | no |

## What Windows gives natively

- **`nvidia-smi`** exists on Windows as on Linux: temperature, fan percentage and the thresholds the driver publishes. The 0.49.57 scan already reads it there.
- **Disk temperature.** The Storage module's `Get-PhysicalDisk | Get-StorageReliabilityCounter` returns `Temperature` (current, °C) and `TemperatureMax` ("the maximum temperature at which the device is capable of normal operation", i.e.
  the disk's own limit, which is what DLLM uses as the limit of a component). It is not populated by every drive or driver (reports on directly attached disks vary), and Microsoft recommends comparing it
  with drives of the same model. DLLM can call it from PowerShell with `subprocess` (nothing to install).
- **ACPI thermal zones** (`MSAcpi_ThermalZoneTemperature` in `root\\WMI`, or the *Thermal Zone Information* performance counters, *to verify*). They report firmware zones, often a board area and not the CPU: a
  Microsoft Q&A thread shows a constant ~27.85 °C on a laptop. They would be listed as **secondary** sensors (never driving a fan, never raising an alarm), as the auxiliary inputs of a board chip already are on Linux.
- **`Win32_TemperatureProbe` and `Win32_Fan`:** Microsoft documents that current WMI implementations do not populate the reading. Not useful.

## Why CPU, fans and board need more

The CPU temperature (digital thermal sensor, read through MSRs) and the fan and voltage chips (Super I/O, SMBus) can only be reached by a kernel driver. The monitoring tools that do it are:

- **LibreHardwareMonitor** (open source, MPL). It moved from the WinRing0 driver, which Windows Defender flags (`HackTool:Win32/Winring0`, CVE-2020-14979, arbitrary memory access for any process), to **PawnIO**, a signed driver
  that runs signed, scriptable modules. PawnIO is installed separately. When LibreHardwareMonitor runs it publishes every sensor through **WMI** in the `root\LibreHardwareMonitor` namespace (`Sensor` instances: name, identifier,
  type Temperature / Fan / Control / Load…, value, min, max). It is **read-only** over WMI (no write method was found in the documentation; to verify in its source).
- **OpenHardwareMonitor:** the same idea in the `root\OpenHardwareMonitor` namespace, but unmaintained.
- **HWiNFO:** exposes its sensors in a **shared memory** area (`Global\HWiNFO_SENS_SM2`, *to verify*) readable with the standard library's `mmap`, and in the registry (the *Gadget* option). The free (personal use) licence
  limits shared memory to 12 hours before it must be re-enabled (secondary source, *to verify*); the Pro licence has no limit.
- **FanControl (Rem0o):** the popular fan control application, built on LibreHardwareMonitor. Its documented command line is `-c/--config`, `-w`, `-m`, `-r`, `-e` and `-sc/--service-client`: it can switch to a
  configuration file, but it has no remote API documented, so it is a **controller to coexist with**, not one DLLM can drive remotely. It is installable with winget, Scoop and Chocolatey.

## Lab results (Windows 11 virtual machines, QEMU, GPU passthrough)

Everything was read through the QEMU guest agent as SYSTEM, which is how DLLM's own service runs on Windows. Only reads, except one short fan test (below).

| Question | Result |
|---|---|
| Does a Windows VM see the host's sensors? | **No.** `MSAcpi_ThermalZoneTemperature`, the *Thermal Zone Information* counters, `Win32_Fan` and `Win32_TemperatureProbe` return nothing. Same as Linux guests. |
| Disks in a VM | `Get-StorageReliabilityCounter` answers but with **zeros** (virtual SAS disks): a 0 °C reading must be ignored, as on Linux. |
| NVIDIA card passed through (RTX 3060, driver 621.24) | `nvidia-smi` works: name, temperature, fan %. `nvml.dll` loads and exports `nvmlDeviceSetFanSpeed_v2`, `nvmlDeviceSetDefaultFanSpeed_v2`, `nvmlDeviceGetFanControlPolicy_v2` and `nvmlDeviceSetFanControlPolicy`; the card has 2 fans. |
| **NVML fan control on Windows** | **Works.** Asking 55 % moved both fans to 53 % and 54 % within 6 s and switched the policy to manual; `nvmlDeviceSetDefaultFanSpeed_v2` gave the fans back to the card's own curve (0 %, idle zero-RPM) and the policy to temperature control. The forum report that the reset does not resume the automatic curve did **not** reproduce. A request for 20 % returned success but the fans stayed above it while ramping down (cards usually have a floor around 30 %). |
| AMD card passed through (RX 7600 XT, RDNA3) | `atiadlxx.dll` is present and loadable by a SYSTEM process. **Reading works** through ADL's `ADL2_New_QueryPMLogData_Get` (P/Invoke from PowerShell; the same calls are reachable from `ctypes`): temperatures (edge, memory, hotspot), fan rpm and percentage, clocks, power. ADL exports the fan write functions (`ADL2_Overdrive6_FanSpeed_Set`, `ADL2_OverdriveN_FanControl_Set`, `ADL2_Overdrive8_Setting_Set`); an RDNA3 card uses the **Overdrive8** interface, whose structures are large. Not written to: it is the owner's own machine. |
| `nvidia-smi.exe` on a machine without an NVIDIA card | Exists (a leftover driver) and fails with a message: the scan must treat it as «no card» (it does: no card matches). |
| LibreHardwareMonitor, OpenHardwareMonitor, HWiNFO | Not installed; the detection probes (`root\LibreHardwareMonitor`, `root\OpenHardwareMonitor`, the HWiNFO shared memory) all answer «absent» without error. They need a **physical** Windows PC to check the shape of their data. |

**Conclusion.** On Windows, GPUs are fully viable: NVIDIA (read and **control**, confirmed) and AMD (read confirmed, control to be built and tested on an owned card). Disks are viable on physical machines. CPU, case fans and board need
a third-party tool (LibreHardwareMonitor or HWiNFO) on a physical machine. A Windows VM sees only its passed-through GPU, exactly like a Linux VM.

## What is implemented (0.49.60)

`dllm/winlhm.py` implements W1 and the control of W3 through LibreHardwareMonitor's library, for a **physical** Windows computer (a virtual one is sent to its host):

- The Cooling tab shows **Download the library**: DLLM fetches `LibreHardwareMonitor.zip` from the project's latest release, checks it against the SHA-256 that GitHub publishes for the asset and unpacks it into DLLM's folder (`lhm`). It installs **no driver**: PawnIO is a kernel driver and the user installs it knowingly
  (without it only disks and memory are read, and DLLM says so).
- A PowerShell bridge, started by DLLM and holding the library, answers `scan`, `set` (with a deadline) and `default`. It gives every control back when the deadline passes, when DLLM dies (its input closes) and on exit.
- Temperatures, fans and controls go through the same code as on Linux (limits and targets of each component, the table of known CPUs, board inputs that never alarm, curves, calibration, stall detection, audit).
- GPUs are left to their own drivers (the bridge does not open them); NVIDIA is still read through `nvidia-smi`.

**Checked on a real library (0.49.61), in a Windows 11 virtual machine:** the library v0.9.6 loads in Windows PowerShell 5.1 as SYSTEM, `IControl` has `SetSoftware`, `SetDefault`, `ControlMode`, `MinSoftwareValue` and `MaxSoftwareValue`, and the bridge starts, scans (the guest's CPU, memory and network; the CPU temperature reads 0 and is ignored), refuses an unknown control, gives back, and exits cleanly. The first run found a bug (the bridge never read its commands) that the fake could not show.

**Still to confirm on a physical computer:** that the controls of a real Super I/O chip show up as `Control` sensors that `SetSoftware` moves, and how the PawnIO driver loads inside DLLM's service.

## Plan

**W0: read, no install (small, safe).** On Windows, DLLM scans: NVIDIA (already), disks (`Get-StorageReliabilityCounter`), ACPI zones as secondary sensors, and **detects** LibreHardwareMonitor, HWiNFO and FanControl (like it
detects CoolerControl on Linux) to tell the user how to get CPU and fan data. The classes and limits are derived exactly as on Linux (table of Ryzen/Intel maximums when the source gives none).

**W1: import from a monitoring tool.** If LibreHardwareMonitor is running, read `root\LibreHardwareMonitor` through `Get-CimInstance` (PowerShell, JSON output), classify each sensor from its identifier
(`/amdcpu/0/temperature/…`, `/intelcpu/…`, `/gpu-nvidia/…`, `/nvme/…`, `/lpc/nct6798d/fan/…`) and show them with the same limits and targets as on Linux; if HWiNFO shared memory is enabled, read it with `mmap`. DLLM
installs nothing and ships no driver: the user installs the tool, which brings its own driver. The channels (`Control` sensors) are shown as read-only.

**W2: GPU control.** **NVIDIA: confirmed in the lab** (see results): `nvmlDeviceSetFanSpeed_v2` and `nvmlDeviceSetDefaultFanSpeed_v2` from `nvml.dll` with `ctypes`, the same code as the Linux helper plus a Windows watcher (there is no `fork`: a detached process that gives the
card back when the deadline passes). NVAPI cooler calls (what *nvfancontrol* and *NvapiFans* use) are not needed. For AMD, **ADL** (`atiadlxx.dll`, C API: Overdrive5, 6, N and 8 fan functions) and the newer **ADLX** (`IADLXManualFanTuning`, COM) are documented; ADL is reachable with `ctypes`.
The same helper rules as on Linux apply: the service already runs as SYSTEM, every order has a deadline, and the card goes back to its own curve when DLLM stops.

**W3: board and CPU fans.** There is no OS API. Honest options, in order of preference: (a) **coexist** with FanControl or the maker's tool and only read; (b) per-vendor **WMI methods** on laptops (Lenovo, ASUS, HP expose fan or thermal-mode methods): case by case and out of the standard library's promise only in being vendor specific; (c) a
**DLLM-owned driver is ruled out** (security, signing, standard-library rule). So board-fan control on Windows depends on a third-party tool; the realistic goal is **reading everything and controlling GPUs**.

## Windows virtual machines

A Windows guest is the same as a Linux guest: **the CPU, board and chassis fans belong to the host** and the guest sees none of them (a virtual ACPI zone at most). What the guest does see:

- A **passed-through GPU** (as in the lab's RTX 3060 and Radeon VMs): `nvidia-smi`, and its fan if the driver allows it. This is the one thing worth testing first: it is what W2 would drive.
- Its own virtual disks: `Get-StorageReliabilityCounter` usually returns nothing for virtual disks.

To see the host, DLLM goes on the host in cooling-only mode, as for Linux (see *Installing DLLM on the host* in [COOLING](COOLING.md)):

- **Linux/Proxmox host:** already implemented (SSH from the panel).
- **Windows host (Hyper-V, VMware Workstation, VirtualBox):** the same card could use the **OpenSSH Server** optional feature of Windows (or PowerShell remoting) to copy `dllm.pyz` and run
  `python dllm.pyz cooling-host`, which would create the scheduled task. It needs Python on that host and an administrator account; the password would follow the same rule (used once, never stored). It is
  not built yet.

## What is still to test

1. **Done in the lab:** NVML on Windows (reads and fan control) and a Windows VM's native sensors (nothing), ADL reading on a Radeon.
2. On a **physical Windows PC** (none in the lab): install LibreHardwareMonitor (with PawnIO) and read `root\LibreHardwareMonitor` with `Get-CimInstance` to settle the shape of W1 and whether it exposes a write method; `Get-StorageReliabilityCounter` on real NVMe and SATA disks; the ACPI zones.
3. Fan control on the Radeon (Overdrive8 through `ctypes`): needs a card that can be moved and put back; the lab's is the owner's gaming machine.

## Sources
- [Win32_TemperatureProbe (Microsoft)](https://learn.microsoft.com/nl-nl/windows/win32/cimwin32prov/win32-temperatureprobe): `CurrentReading` is not populated by current WMI implementations.
- [Microsoft Q&A: exact CPU temperature with wmic](https://learn.microsoft.com/en-ca/answers/questions/4323807/how-do-i-get-exact-cpu-temps-using-cmd-wmic): `MSAcpi_ThermalZoneTemperature` returning a constant board-area value.
- [Intel community: CPU temperature and fan speed](https://community.intel.com/t5/Software-Archive/CPU-Temperature-and-FAN-Speed/m-p/856470): CPU temperature and fan chips need a kernel driver.
- [Get-StorageReliabilityCounter (Microsoft)](https://learn.microsoft.com/en-us/powershell/module/storage/get-storagereliabilitycounter) and [MSFT_StorageReliabilityCounter](https://learn.microsoft.com/en-sg/windows-hardware/drivers/storage/msft-storagereliabilitycounter): `Temperature`, `TemperatureMax`.
- [LibreHardwareMonitor WMI connector](https://sentrysoftware.com/docs/hardware-connectors/latest/connectors/MS_HW_LibreHardwareMonitor.html): namespace `root\LibreHardwareMonitor`, fan sensors.
- [Rainmeter HardwareMonitor](https://github.com/msaadsaeed/Rainmeter-HardwareMonitor): sensor types (Temperature, Fan, Control…) read through WMI.
- [WinRing0 to PawnIO discussion (ZenTimings)](https://github.com/irusanov/ZenTimings/discussions/90), [OhmGraphite release notes](https://newreleases.io/project/github/nickbabcock/OhmGraphite/release/v0.36.0) and [OpenRGB PawnIO merge request](https://gitlab.com/CalcProgrammer1/OpenRGB/-/merge_requests/2833): why and how the tools moved off WinRing0.
- [NVML device commands (NVIDIA)](https://docs.nvidia.com/deploy/nvml-api/group__nvmlDeviceCommands.html) and [forum thread on `nvmlDeviceSetDefaultFanSpeed_v2`](https://forums.developer.nvidia.com/t/nvmldevicesetdefaultfanspeed-v2-does-not-resume-fan-speed-algorithm-please-fix/214430).
- [nvfancontrol](https://github.com/foucault/nvfancontrol) and [NvapiFans](https://github.com/conchyliculture/NvapiFans/blob/master/win/README.md): NVAPI fan control on Windows.
- [ADL SDK (AMD)](https://gpuopen-librariesandsdks.github.io/adl) and [ADLX `IADLXManualFanTuning`](https://gpuopen.com/manuals/adlx/adlx-sdk-references/adlx-interfaces/gpu-tuning/iadlxmanualfantuning/settargetfanspeed/): AMD's documented fan APIs.
- [FanControl documentation](https://www.getfancontrol.com/docs): command line options.
- [HWiNFO shared memory reader (.NET)](https://packages.nuget.org/packages/Hwinfo.SharedMemory.Net/4.0.0) and [ghacks on the licence limit](https://www.ghacks.net/2018/12/20/hwinfo-6-0-released-with-monitoring-optimizations/).
