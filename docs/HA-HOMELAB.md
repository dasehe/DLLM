# High availability in a homelab or small business

> Spanish version: [es/HA-HOMELAB.md](es/HA-HOMELAB.md) · Reference: [USAGE](USAGE.md#high-availability-several-orchestrators-only-one-in-charge)

DLLM is made to squeeze every machine of a LAN or VLAN into running big models. The orchestrator is the one piece the rest depends on: if it dies, nobody can
load or ask anything until you notice. **High availability (HA)** keeps a second orchestrator ready so that this does not happen — with almost no extra cost.

## Is it worth it?
- **Yes** if the cluster is used by other people or by services (a chat for the family or the team, scripts, an automation) and you do not want to be the one who restarts it at 3 a.m.
- **Not needed** if you are the only user and restarting takes you a minute. Everything in this guide is optional.

## What a standby costs
Measured with real processes (Python 3.13, an LXC container with 4 cores, two mock nodes and a model loaded):

| | RAM | CPU (average over 90 s) | Notes |
|---|---|---|---|
| Orchestrator in charge | ~60 MiB (+ the model server it launches) | 0.2 % | the normal orchestrator |
| **Standby** | **~33 MiB** | **0.02 %** | a small server that forwards to the active one, copies the configuration every 10 s and watches it |
| Configuration copy | ~2 KiB here (tens of KiB with many users) | every 10 s | the only regular traffic |

A standby is, in practice, **free**: it can live on a machine that already does something else (a node, a NAS VM, an old mini PC). It only starts to cost something **when it takes
over**, because then it runs the orchestrator: it needs DLLM's llama.cpp installed (the installer does it) and the RAM that the model's server needs, like any orchestrator.

## How many orchestrators
**Two.** A cluster needs at least two from the start, and with two the nodes themselves referee (no third machine, no "quorum"). Add a third only if you want a second backup.
The one with priority 1 is the preferred one; if it comes back after a failure it returns as a standby (it does not take control back by itself: hand control to it when you want).

## The models: share them, do not copy them
The orchestrator that takes over needs the model **files** to reload what was loaded. Two ways:

1. **A shared folder (recommended).** Put the models folder on a NAS or shared disk and give **every orchestrator the same path** (an SMB/NFS mount). Then in the panel
   choose *Copy models to standbys → none*: there is nothing to copy and no disk is duplicated.
2. **Automatic copy.** If there is no shared storage, leave *the loaded ones*: each standby copies, from the active one, only the files of the models that are loaded (resumable, only if it has
   free disk). Be careful with 30–70 GB models on small disks: choose a standby with room or use the shared folder.

## A fixed address for your applications
Your apps must not care who is in charge. The cluster has a **fixed IP** that only the active orchestrator puts on its network card (details in [USAGE](USAGE.md#fixed-address-for-clients-floating-ip)):

- DLLM picks a **free IP** for you when you create the cluster, or you type yours.
- Put it **outside your router's DHCP range** (or reserve it there), on the **same subnet** as the orchestrators, and use the **same port** on all of them.
- Orchestrators must be real or virtual machines. An unprivileged container (for example a default Proxmox LXC) cannot add IPs.
- Linux: run `dllm vip setup` once (sudo) if the installer did not; Windows: nothing to do.
- Without a fixed IP everything works too: any orchestrator forwards to the active one, you just choose which address to use. A DNS name pointing to a DHCP-reserved address is another fine option.

## Set it up in five steps
1. Install DLLM on the main orchestrator and on the second one (**the same version**; nodes must be 0.49.0 or later, older ones are updated by hand).
2. In the main one: *System → High availability → Create cluster*. Name it and (optionally) type the fixed IP. It shows an **invitation code**.
3. In the second one: *System → High availability → Join an existing cluster*, paste the code. In seconds it is a standby.
4. In the main one, check the table: both members, the second one *on standby* and synced, and the fixed address *set now*.
5. Point your apps to `http://FIXED_IP:PORT/` and **try it once**: use *Hand over control* and check that everything keeps answering; then hand it back.

## Maintenance without outages
- **Shutting down or updating the active one on purpose:** in the table press *Put this one in maintenance* (or *Hand over control*). It passes control to the standby and stays out of the running; then do what you need. When you finish, take it out of maintenance.
- **Never rely on Windows' shutdown** for this: Windows kills the process without warning and it is handled like a crash (~25 s). Hand control over first.
- **Taking a standby out for a while** (updates, moving it): mark it *Maintenance* so it does not take control if the active one fails meanwhile.
- **Updating DLLM:** keep the same version on every orchestrator. A good order is: update the standby (in maintenance), hand control to it, update the former active one and bring it back.

## What to expect when something fails
| What happens | What you see |
|---|---|
| The active **machine** dies or is powered off | the standby takes over in ~15–25 s and the fixed IP answers again; a loaded model is restored in 1–3 min (it depends on its size) |
| The active **process** dies but the machine stays | the same, plus a few seconds while the old fixed IP expires |
| You hand control over on purpose | a few seconds, no restart of the models if you wait for the panel |
| The network between orchestrators breaks (not towards the nodes) | nothing: the nodes keep obeying the active one; no split brain |
| The active one loses its nodes (cut off) | after 30–40 s another standby that does reach them takes over; the panel warns |

## Checklist if something does not work
- Clocks: no NTP needed (DLLM compensates differences in its own messages); syncing them is still advisable for logs and certificates.
- Firewall: DLLM opens its own ports; a standby also needs to be reachable on the panel port from the other orchestrators.
- Same subnet and free IP for the fixed address; `dllm vip status` tells whether this machine can set it.
- `dllm ha status` shows who is in charge, the generation and who answers. *Nodes still to be reunited* appear if you dissolved the cluster while some node was off: they are told when they come back.
- Nodes older than 0.49.0 are flagged as unprotected: update them by hand.
