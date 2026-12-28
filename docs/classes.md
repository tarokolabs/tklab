# Run a class

English | [繁體中文](classes.zh-TW.md)

## What a student gets

- A VM, `lab-<class>-<student>`, tagged `lab;class-<class>;expires-<date>`. The student has sudo in their own VM; VMs are isolated from each other by hardware virtualization.
- A Guacamole account: the student's name, or `<class>-<number>` for numbered students.
- Two connections. `<class>-<student> SSH`, and `<class>-<student> Browser`, which is RDP straight into a Firefox window; closing the browser ends the connection, and there is no desktop.

## Class files

The flags of `create class` and `-f` exclude each other. A class file is TOML. `students` gives names and `count` a number, one of the two; `[vm]` overrides the defaults of the [configuration](configuration.md), and `[[students_override]]` overrides a single student:

```toml
name = "k8s-101"
expires = 2026-10-20
init_cluster = "default"
students = ["alice", "bob", "carol"]

[vm]
memory = 16384

[[students_override]]
name = "carol"
memory = 32768
init_cluster = "ha"
```

`tklab describe class <class> -o toml` turns an existing class back into this format; change the name and you can open another.

## A cluster for every student

With `--init-cluster` (`init_cluster` in the file), once a VM is connected to Guacamole, tklab goes through qemu-guest-agent as the VM's user `tk` to create a cluster and run `tkctl use` and `tkctl verify`. A student logs in to a verified cluster, with `~/.kube/config` pointing at it. Without it no cluster is created.

| Value | Cluster |
|---|---|
| `default` | tkctl's default, `tkctl create cluster tk8s` |
| a tk8s preset name, such as `ha` | `tkctl create cluster tk8s --preset <name>` |
| a path ending in `.yaml` | that tk8s `cluster.yaml`, through `tkctl create cluster -f` |

`init_cluster` at the top of a class file is the default for the class; the one in `[[students_override]]` wins for that student.

**Presets.** tklab knows no preset names itself: it passes lowercase letters, digits and `-` on as they are, and tkctl in the VM refuses a wrong one. The [tk8s documentation](https://github.com/tarokolabs/tk8s#readme) lists them. The template needs a tk8s newer than v2026.12.3, because older versions call the flag `--mode`; with such a template the roster's error column shows tkctl's `unrecognized arguments`.

**Files.** The path is relative to the class file, or to the current directory for the flag. tklab checks that the file exists, is at most 60 KiB and has a `name:` line directly under `metadata:`. It runs `use` and `verify` with that name and has no YAML parser; as in tkctl, the name has at most 16 characters. The file is written to `/var/lib/tklab/cluster.yaml` in the VM through the guest agent.

**Size and time.** `ha` (3 control planes, 3 workers, two routers) on a student VM of the default size (8 cores, 24G) takes about 5 minutes from `create class` to ready and uses 5.5G of memory after verify, so the VM needs no extra resources. At most two clusters are created at a time on one PVE node, since more would compete for bandwidth while pulling images and time out. Each may take up to 20 minutes.

**Slow nodes.** `wait_scale = 3` at the top of the class file runs every student's `tkctl` with `TK_WAIT_SCALE=3`: each of tkctl's wait limits (the router's boot, the apiserver, Cilium, nodes Ready, `verify`'s checks) becomes three times as long, and tklab's own 20 minutes for the build too. Use it for a large class or busy PVE nodes; any positive number works (`2.5` too). It needs tk8s v2026.12.3 or later in the template; without it, tkctl's limits apply. `describe class -o toml` cannot read it back from the VMs, so keep it in your class file.

## The roster

VMIDs, IPs, Guacamole credentials, the password of the VM's `student` user and the reasons for failures are written to `$XDG_STATE_HOME/tklab/<class>.csv` (default `~/.local/state/…`) with mode 0600. `tklab describe class <class> --roster` prints it.

If a class has VMs but its roster is missing, `create class` refuses, so as not to create duplicates.

## Continue after a failure

`--parallel N` (default 5) is how many students are provisioned at once. When one fails the others carry on, the roster's `error` column has the reason, and the exit code is 1. Remove the cause and **run the same `create class` again**. Finished students are left alone; the rest continue from where they stopped:

| Where it stopped | What the next run does |
|---|---|
| the clone failed | clones again |
| still migrating (the VM has a lock), or still cloning (not in the pool yet, but the VMID is taken) | leaves it for the run after |
| already off the template's node | configures and starts it where it is |
| still on the template's node | migrates it, then configures it |
| the VM is gone, or its VMID now belongs to another VM | clones again |
| no IP | waits for one again |
| Guacamole not finished | creates what is missing |

When a clone request got no answer, the roster still keeps the VMID, so the VM is not cloned twice.

### When the cluster step failed

Such a failure is only recorded in the `error` column; the VM and the account stay, and running the same `create class` again redoes only the cluster. The output inside the VM is in `/var/log/tklab-k8s.log`.

The rerun first writes the VM's tag again with the current value, and sends a cluster.yaml again. Then:

- **Same `init_cluster` as before** (for a file the content counts; the tag has its hash): the same `tkctl create` runs again and continues from the step that failed.
- **Another value, or a changed file**: the cluster left from last time is removed with `tkctl delete cluster` before creating the new one, because tkctl would resume half a cluster with its old topology and ignore the new value.
- **`init_cluster` removed for this student**: only the error and the tag are cleared; whatever is in the VM stays.
- **Another cluster name in the file**: the cluster with the old name stays in the VM; delete it yourself with `tkctl delete cluster`.

While a cluster is being created the VM holds `/run/tklab-k8s.lock`. After a timeout, `tkctl create` is in fact still running in the VM: a rerun cannot get the lock, records that the previous one is still running and leaves it alone. Run it again once that has finished.

The VM gets another tag, `k8s-<value>` (`k8s-file-<content hash>` for a file), and `describe -o toml` writes it back into each student's `[[students_override]]`. For a file it can only write the placeholder `init_cluster = "cluster.yaml"` with a comment; point it at the original file.

This step needs `VM.GuestAgent.Unrestricted` on the role that creates classes. An older installation gets it by running `tklab init pve` again.

### Clones and migrations that take too long

With `pve.clone_storage`, the limit for clones and migrations follows the size of the template's disk: 30 seconds per GiB, at least 15 minutes. PVE finishes the work even when tklab stops waiting. The roster says `clone: still running` or `migrate: still running` (the exit code of that run is still 1), and the next `create class` continues with the configuration without cloning again.

- The roster says that a VM has a lock, but no task is running in PVE: run `qm unlock <VMID>` on the node, as the message says.
- It keeps saying "not in the pool yet": check with `qm config <VMID>` that it is this student's VM, then `qm destroy` it as the message says.

Queries (GET) from `create class` to the PVE API that hit a broken connection or a 596, 502 or 503 are retried three times, after 2, 4 and 8 seconds.

## Delete a class

`tklab delete class <class>` removes one class. `tklab delete class --expired` removes every class whose expiry date has passed.

## Renamed options

The old `--k8s` and `k8s = true` are now `--init-cluster default` and `init_cluster = "default"`.
