# Configuration

English | [繁體中文](configuration.zh-TW.md)

The configuration is `$XDG_CONFIG_HOME/tklab/config.toml` (default `~/.config/tklab/config.toml`). `tklab init` writes it with comments.

## Settings

### `[pve]`

| Setting | Default | Meaning |
|---|---|---|
| `url` | required | for example `https://pve-node1:8006` |
| `token_id` | required | the token for classes, `user@realm!tokenid` |
| `build_token_id` | `token_id` | the token for `create template` |
| `node` | required | node for new VMs; `"auto"` spreads them over the online nodes |
| `nodes` | all online nodes | the nodes `auto` may use, such as `["pve-node6", "pve-node7"]` |
| `pool` | required | every VM tklab touches is in this pool |
| `storage` | required | shared storage with images, snippets and import content |
| `clone_storage` | none | node-local storage for student VMs, see [below](#where-vm-disks-live) |
| `clone_parallel` | `2` | with `clone_storage`: clones and migrations at one time |
| `template` | required | VMID of the template |
| `vmid_range` | required | VMIDs for student VMs, `[3100, 3199]` |
| `bridge` | required | the bridge the VMs attach to |
| `ca_file` | system CAs | PVE's CA |

PVE's TLS certificate is always verified. For a self-signed CA point `ca_file` at it (`/etc/pve/pve-root-ca.pem` on PVE).

### `[guacamole]`

| Setting | Default | Meaning |
|---|---|---|
| `url` | required | for example `https://guac.example` |
| `username` | required | the service account |

### `[vm]`

| Setting | Default | Meaning |
|---|---|---|
| `cores` | `8` | CPU cores |
| `memory` | `24576` | MiB |
| `balloon` | `8192` | MiB |
| `disk` | `"60G"` | disk size after cloning |

A [class file](classes.md#class-files) can override these.

### `[template]`

| Setting | Default | Meaning |
|---|---|---|
| `image_url` | required | the Debian cloud image |
| `image_sha512` | required | its checksum |
| `tk8s_version` | `"main"` | the tk8s tag or branch to install, v2026.10.7 or newer |
| `k8s` | that tk8s version's default | the Kubernetes version whose images are pulled ahead |
| `snippets_dir` | none | the storage's `snippets/`, when it is mounted on this machine |
| `disk` | `"12G"` | the template's own disk; keep it small |

## Where VM disks live

**Linked clones**, without `clone_storage`: 11 seconds per VM, but all I/O goes through the shared storage.

**Full clones**, with for example `clone_storage = "local-lvm"`: each VM is cloned to the local storage of its node, and disk I/O no longer goes through the NAS. A class takes about 1 to 2 minutes per VM. `node = "auto"` picks the node with the most free space on that storage and skips those with less than 32 GiB left. The interactive `init` asks about this when it sees a node with lvmthin or zfs storage.

The template's disk is only `template.disk` and is grown to `vm.disk` after cloning, because a full clone and a migration move the whole virtual disk.

Full clones are all made on the template's node and then migrated, so this part has a limit of its own. `clone_parallel` is the number of clones plus migrations at one time on the template's node, separate from `--parallel`: with `--parallel 8`, eight VMs still do not copy data at once.

## Secrets

Tokens and passwords are read from environment variables or `secrets.env` next to the configuration (mode 0600, written by `init`). The environment wins.

| Variable | Secret |
|---|---|
| `TK_LAB_PVE_TOKEN` | the PVE token for classes |
| `TK_LAB_PVE_BUILD_TOKEN` | the PVE token for `create template` |
| `TK_LAB_GUAC_PASSWORD` | the password of the Guacamole service account |
| `TK_LAB_GUAC_TOTP_SECRET` | its TOTP secret, only when Guacamole requires TOTP |
