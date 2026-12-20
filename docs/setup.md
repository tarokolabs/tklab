# Prepare PVE and Guacamole

English | [繁體中文](setup.zh-TW.md)

This is done once, in two steps: `tklab init`, then `tklab create template`.

## `tklab init`

It does three things in order. Each can be run again: what exists is completed or skipped.

1. **The configuration**, `$XDG_CONFIG_HOME/tklab/config.toml`. See [the three ways](#three-ways-to-give-the-values) below.
2. **PVE**: creates seven roles, the user `lab@pve`, the pool, two tokens and the ACLs, and downloads PVE's CA to `pve-root-ca.pem` for `ca_file` in the configuration. This needs an administrator: the interactive mode asks for the password without showing it, otherwise it is read from `TK_LAB_PVE_ADMIN_PASSWORD` (the account is `--pve-admin`, default `root@pam`).
3. **Guacamole**: creates the service account `tklab` with only three permissions, and enrols it when TOTP is in use. The administrator's password comes from a hidden prompt or `TK_LAB_GUAC_ADMIN_PASSWORD` (the account is `--guacamole-admin`, default `guacadmin`).

Administrator passwords are used on the spot and never written to a file or a log. The secrets it generates (two PVE tokens, the Guacamole password and TOTP secret) go to `$XDG_CONFIG_HOME/tklab/secrets.env` (mode 0600); an environment variable of the same name wins.

`tklab init pve` and `tklab init guacamole` do one side only. Rebuilding the template makes PVE drop the ACL of `/vms/3900`; running `init pve` once puts it back.

### Three ways to give the values

- **Interactive**, with no arguments. It logs in to PVE first and offers only shared storages that can hold images, snippets and imports, and bridges and nodes that exist. The sha512 of the Debian image is fetched for you.
- **Flags**: `--pve-url`, `--storage` and `--guacamole-url` are required, the rest have defaults. The sha512 is fetched for you here too.
- **`-f FILE`**, a file you wrote. It is copied as is, so it has to have `template.image_sha512` filled in.

### Without giving tklab an administrator password

`--manual` prints the equivalent `pveum` script and the list of settings for Guacamole, for you to apply.

## `tklab create template`

Add `--node` when `pve.node` is `auto`.

1. The first run only writes the cloud-init snippet to this machine and prints an `scp` command. PVE's API does not accept snippets, so copy it to the storage's `snippets/` yourself once. When that directory is mounted on the instructor's machine, set `template.snippets_dir` and it is written there directly.
2. Run it again. It imports the image and at the first boot installs tk8s, xrdp and the browser, pulls every image a cluster needs into tk8s's shared image store with `tkctl pull images`, and installs the CNI plugins with `tkctl create cluster --phase nodes/cni-plugins`. It then shuts the VM down and turns it into a template. This takes about 15 minutes, and afterwards no student VM downloads anything to create a cluster.

This needs tk8s v2026.10.7 or newer. Without `template.k8s` or `--k8s`, the images are those of that tk8s version's default Kubernetes, the same one `tkctl create cluster` picks in a student VM; pinning another is useful only for classes whose clusters use that version too.

**After changing the settings**, run `create template` again. The snippet has the tk8s version and the pre-pulled version written into it, so tklab notices that the one on the storage is out of date, rewrites the local copy and prints the `scp` command again (or rewrites it in `snippets_dir`).

**When it fails**, the VM is left running, and after the timeout the command tells you to look at its console.

## Permissions

### PVE

A dedicated user, `lab@pve`, with two tokens:

- The token for classes can only clone the template, manage the VMs in the `lab` pool, allocate space on one storage and use one bridge.
- The token for the template can also write images, use snippets and have a node download a URL. PVE requires `Datastore.Allocate` for snippets, which also allows deleting volumes on that storage, so once the template is built we suggest `pveum user token remove lab@pve tklab-build`; create it again when you rebuild.

Nothing is granted on `/`, `/vms` or `/nodes`, so VMs outside the pool are out of reach. `tklab init` sets this up, and `--manual` prints the equivalent `pveum` commands. PVE 8 or newer is needed for `VM.GuestAgent.Audit`.

`node = "auto"` places VMs on the online nodes in turn. The token cannot see the nodes' memory; where it can, the emptiest node goes first.

### Guacamole

The service account has only `CREATE_USER`, `CREATE_CONNECTION` and `CREATE_CONNECTION_GROUP`. It manages the objects it created and cannot touch anyone else's. Guacamole 1.5 or newer is needed.
