"""create / destroy / list / describe: the flows that drive the PVE and Guacamole clients."""

from __future__ import annotations

import contextlib
import hashlib
import math
import re
import secrets
import string
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path

from . import classdef, roster
from .classdef import ClassDef, Student, vm_name
from .config import Config
from .guac import RDP_PARAMS, SSH_PARAMS, GuacError
from .pve import TRANSIENT, PveError, tags

VM_USER = "tk"  # the one account in every VM; the learner logs in as it
ALPHABET = string.ascii_letters + string.digits
AGENT_TIMEOUT = 300
CLONE_TIMEOUT = 300
FULL_CLONE_TIMEOUT = 900  # the least a full clone or a migration is waited for
PLACE_SECONDS_PER_GIB = 30  # beyond that, the template's disk size decides
MIN_FREE = 32 * 1024**3  # a node needs this much free on the clone storage to take a VM
K8S_TIMEOUT = 1200  # a cluster pulls its images from the internet; 20 min covers a slow link
K8S_POLL = 10
K8S_PER_NODE = 2  # more clusters at once on one PVE node starve each other during image pulls
K8S_LOG = "/var/log/tklab-k8s.log"
K8S_FILE = "/var/lib/tklab/cluster.yaml"  # where a student's cluster.yaml lands in the VM
K8S_BUSY = 75  # a rerun's exit code when the previous attempt's tkctl is still running
K8S_LOCK = "/run/tklab-k8s.lock"  # held by the build while it runs
K8S_CLUSTERS = "/opt/taroko/clusters"  # tkctl's state, one directory per cluster
SIZE_RE = re.compile(r"^(\d+)([KMGT])$")
UNITS = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


class ProvisionError(Exception):
    pass


def place_timeout(disk_bytes: int) -> int:
    """How long a full clone or a migration of a disk this big is waited for. Running out is
    not a failure: the roster says the task is still running and a rerun finishes the seat."""
    return max(FULL_CLONE_TIMEOUT, PLACE_SECONDS_PER_GIB * math.ceil(disk_bytes / 1024**3))


def _still_running(err: PveError) -> bool:
    """wait_task gave up waiting; the task itself goes on in PVE."""
    return err.status == 504


def _password(n: int = 16) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(n))


def guac_user(class_name: str, student_name: str) -> str:
    """Numbered students get a class-prefixed login; named students log in as themselves."""
    return f"{class_name}-{student_name}" if student_name.isdigit() else student_name


def size_bytes(size: str) -> int:
    m = SIZE_RE.match(size)
    if not m:
        raise ValueError(f"disk size must look like 60G, got {size!r}")
    return int(m.group(1)) * UNITS[m.group(2)]


def k8s_timeout(wait_scale: float | None) -> int:
    """How long tklab waits for a build: K8S_TIMEOUT, stretched like tkctl's own waits."""
    if wait_scale is None:
        return K8S_TIMEOUT
    return max(K8S_TIMEOUT, math.ceil(K8S_TIMEOUT * wait_scale))


def k8s_command(
    init_cluster: str,
    cluster_name: str,
    *,
    rerun: bool,
    fresh: bool = False,
    wait_scale: float | None = None,
) -> list[str]:
    """The guest-agent command that builds the student's cluster: tkctl as the VM user, output
    to K8S_LOG. A cluster.yaml is made world-readable first (the agent writes it 0666).

    The command holds K8S_LOCK for as long as the build runs (a timed-out build keeps going in
    the VM), so a rerun that cannot take it exits K8S_BUSY before touching the file or the
    log. A rerun repeats the same `tkctl create`, which picks up from the phase that failed;
    `fresh` (init_cluster or the file changed since) deletes the old cluster first, since
    tkctl would resume it with its old values."""
    if init_cluster == "default":
        create = "tkctl create cluster tk8s"
    elif classdef.is_file(init_cluster):
        create = f"tkctl create cluster -f {K8S_FILE}"
    else:
        create = f"tkctl create cluster tk8s --preset {init_cluster}"
    if rerun and fresh:
        create = f"tkctl delete cluster {cluster_name} --yes; {create}"
    elif rerun:  # a build that outlived the wait may be done by now; create refuses a Ready one
        state = f"{K8S_CLUSTERS}/{cluster_name}/cluster.yaml"
        ready = f'grep -A1 -x status: {state} | grep -qx "  phase: Ready"'
        create = f"{{ {ready} || {create}; }}"
    inner = f"{create} && tkctl use cluster {cluster_name} && tkctl verify cluster {cluster_name}"
    if wait_scale is not None:  # tkctl's create and verify both read it
        inner = f"export TK_WAIT_SCALE={wait_scale!r}; {inner}"
    # this shell holds the lock until the build ends; the build itself gets fd 9 closed, so
    # tkctl's children (containers, units) cannot keep it after
    busy = f"exec 9>{K8S_LOCK}; flock -n 9 || exit {K8S_BUSY}; "
    root = ""
    if classdef.is_file(init_cluster):  # sent next to it: a running build keeps its file
        root = f"mv -f {K8S_FILE}.next {K8S_FILE} && chmod 0644 {K8S_FILE} && "
    run = f"/usr/sbin/runuser -u {VM_USER} -- bash -lc '{inner}' 9>&- > {K8S_LOG} 2>&1"
    return ["/bin/bash", "-c", f"{busy}{root}{run}"]


def file_digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _k8s_tag(init_cluster: str, text: str | None = None) -> str:
    """What the VM's tag says was asked of it; a file by its content (`text`, as sent), so
    that a rerun can tell a changed file (delete and rebuild) from the same one (resume)."""
    if not classdef.is_file(init_cluster):
        return f"k8s-{init_cluster}"
    return f"k8s-file-{file_digest(text)}" if text is not None else "k8s-file"


def _tags(cd: ClassDef, s: Student, text: str | None = None) -> str:
    t = ["lab", f"class-{cd.name}"]
    if cd.expires:
        t.append(f"expires-{cd.expires.isoformat()}")
    if s.init_cluster is not None:
        t.append(_k8s_tag(s.init_cluster, text))
    return ";".join(t)


def init_cluster_of(vm: dict) -> str | None:
    """The init_cluster a VM's tag records; a bare `k8s` tag (before init_cluster) is default."""
    for t in tags(vm):
        if t == "k8s":
            return "default"
        if t == "k8s-file" or t.startswith("k8s-file-"):
            return classdef.FILE_PLACEHOLDER
        if t.startswith("k8s-"):
            return t.removeprefix("k8s-")
    return None


def _tag_value(vm: dict, prefix: str) -> str | None:
    return next((x.removeprefix(prefix) for x in tags(vm) if x.startswith(prefix)), None)


def _disk_size(config: dict, default: str) -> str:
    parts = str(config.get("scsi0", "")).split(",")
    return next((p.removeprefix("size=") for p in parts if p.startswith("size=")), default)


class _Cloner:
    """Hands out VMIDs and posts clones under one lock.

    The token only sees pool VMs, and a clone joins the pool at the end of its task, so the
    allocator must remember every id it handed out or saw rejected; /cluster/nextid confirms
    each candidate against the whole cluster.
    """

    def __init__(self, cfg: Config, pve, template_node: str):
        self.cfg = cfg
        self.pve = pve
        self.template_node = template_node
        self.lock = threading.Lock()
        self.taken: set[int] = set()

    def clone(self, name: str, target: str) -> tuple[int, str]:
        """Clone the template for `name`. With a clone storage the copy lands next to the
        template (PVE cannot clone onto another node's local storage); the caller migrates."""
        lo, hi = self.cfg.pve.vmid_range
        cs = self.cfg.pve.clone_storage
        with self.lock:
            while True:
                vmid = self.pve.next_vmid(lo, hi, exclude=self.taken)
                self.taken.add(vmid)
                try:
                    upid = self.pve.clone(
                        self.template_node,
                        self.cfg.pve.template,
                        vmid,
                        name,
                        self.cfg.pve.pool,
                        self.template_node if cs else target,
                        full=bool(cs),
                        storage=cs,
                    )
                except PveError as e:
                    if "already exists" in str(e):
                        continue
                    e.vmid = vmid  # type: ignore[attr-defined]  # for a reply that got lost
                    raise
                return vmid, upid


def _pick_nodes(pve, cfg: Config) -> list[str]:
    """Online nodes for `auto`: with a clone storage, the ones with room, fullest-free first."""
    nodes = pve.online_nodes()
    if cfg.pve.nodes:
        allowed = [n for n in nodes if n in cfg.pve.nodes]
        if not allowed:
            raise ProvisionError(
                f"none of pve.nodes ({', '.join(cfg.pve.nodes)}) is online; "
                "fix the list or pick a node with --node"
            )
        nodes = allowed
    cs = cfg.pve.clone_storage
    if not cs:
        return nodes
    free = {n: pve.storage_avail(n, cs) for n in nodes}
    roomy = sorted((n for n in nodes if free[n] >= MIN_FREE), key=lambda n: -free[n])
    if not roomy:
        raise ProvisionError(
            f"no online node has {MIN_FREE // 1024**3} GiB free on {cs}; "
            "free space or pick a node with --node"
        )
    return roomy


class _Class:
    """Everything one create() run shares: config, clients, node choice, template facts."""

    def __init__(self, cd: ClassDef, cfg: Config, pve, guac, log, sleep=None):
        self.cd, self.cfg, self.pve, self.guac, self.log = cd, cfg, pve, guac, log
        self.sleep = sleep or time.sleep  # resolved late so tests can patch time.sleep
        self.group_id = guac.ensure_group(cd.name)
        template_node = pve.vm_node(cfg.pve.template)
        self.cloner = _Cloner(cfg, pve, template_node)
        tpl = pve.vm_config(template_node, cfg.pve.template)
        self.template_disk = size_bytes(_disk_size(tpl, cfg.vm.disk))
        fixed = cd.node or cfg.pve.node
        self.nodes = _pick_nodes(pve, cfg) if fixed == "auto" else [fixed]
        self._slots: dict[str, threading.BoundedSemaphore] = {}
        self._slots_lock = threading.Lock()
        # full clones and migrations all read the template's node: at most clone_parallel of
        # them at once, however many students --parallel runs (linked clones are not limited)
        self.placing: contextlib.AbstractContextManager = (
            threading.BoundedSemaphore(cfg.pve.clone_parallel)
            if cfg.pve.clone_storage
            else contextlib.nullcontext()
        )
        self.place_timeout = place_timeout(self.template_disk)

    def node_for(self, index: int) -> str:
        return self.nodes[index % len(self.nodes)]

    def k8s_slot(self, node: str) -> threading.BoundedSemaphore:
        """At most K8S_PER_NODE clusters are built at the same time on one PVE node."""
        with self._slots_lock:
            return self._slots.setdefault(node, threading.BoundedSemaphore(K8S_PER_NODE))


def _clone_and_start(c: _Class, s: Student, node: str) -> roster.Entry:
    """Clone, then configure and start the VM. The returned entry carries the VM password."""
    name = vm_name(c.cd.name, s)
    unplaced = roster.Entry(s.name, 0, node, "", "", "")
    try:
        want = size_bytes(s.disk)
    except ValueError as e:
        return replace(unplaced, error=str(e))
    if want < c.template_disk:
        return replace(unplaced, error=f"disk {s.disk} is smaller than the template disk")
    cs = c.cfg.pve.clone_storage
    timeout = c.place_timeout if cs else CLONE_TIMEOUT
    with c.placing:
        try:
            vmid, upid = c.cloner.clone(name, node)
        except PveError as e:
            # no answer is not a no: PVE may have made the clone, so keep its VMID for the
            # rerun to look at (pve.TRANSIENT and a gateway timeout)
            lost = e.status in (*TRANSIENT, 504)
            kept = getattr(e, "vmid", 0) if lost else 0
            return replace(unplaced, vmid=kept, error=f"clone: {e}")
        # from here the roster keeps the VMID: a rerun looks at what PVE has
        where = c.cloner.template_node if cs else node
        try:
            c.pve.wait_task(upid, timeout=timeout)
        except PveError as e:
            why = "still running; rerun later to finish" if _still_running(e) else str(e)
            return replace(unplaced, vmid=vmid, node=where, error=f"clone: {why}")
        if cs and node != where:
            # The full clone sits on the template's node; move it (disk included) to its own node.
            failed = _migrate(c, vmid, where, node)
            if failed is not None:
                return replace(unplaced, vmid=vmid, node=failed[0], error=failed[1])
    return _setup(c, s, roster.Entry(s.name, vmid, node, "", "", "", _password()))


def _migrate(c: _Class, vmid: int, source: str, target: str) -> tuple[str, str] | None:
    """Move a stopped VM; None once it is on target, else (the node it is taken to be on, the
    roster error). A move that outlasts its wait goes on in PVE: the seat names the target."""
    try:
        c.pve.wait_task(c.pve.migrate(source, vmid, target), timeout=c.place_timeout)
    except PveError as e:
        if _still_running(e):
            return target, f"migrate: still running to {target}; rerun later to finish"
        return source, f"migrate: {e}"
    return None


def _resume_placement(c: _Class, s: Student, index: int, e: roster.Entry) -> roster.Entry:
    """A seat whose clone or migration did not finish: PVE says where the VM is now. Locked or
    not visible yet: leave it for the next rerun. Off the template's node: set it up where it
    is. Still on it: move it, then set it up. Gone: clone it again."""
    kind = e.error.split(":", 1)[0]
    if kind not in ("clone", "migrate"):
        kind = "clone"
    try:
        return _place_again(c, s, index, e, kind)
    except PveError as err:  # keep the seat on this path; connect alone would skip setup
        return replace(e, error=f"{kind}: {err}")


def _place_again(c: _Class, s: Student, index: int, e: roster.Entry, kind: str) -> roster.Entry:
    name = vm_name(c.cd.name, s)
    vm = next((v for v in c.pve.pool_vms(c.cfg.pve.pool) if v.get("vmid") == e.vmid), None)
    if vm is None:
        if not c.pve.vmid_free(e.vmid):
            # a full clone joins the pool only when it ends; until then only nextid sees it
            return replace(
                e,
                error=(
                    f"{kind}: still running (VM {e.vmid} not in the pool yet); rerun later. "
                    f"If PVE runs no clone task for it and qm config {e.vmid} names "
                    f"{name}, remove it with: qm destroy {e.vmid}"
                ),
            )
        return _clone_and_start(c, s, c.node_for(index))
    if vm.get("name") != name:  # the id went back to PVE and now belongs to another VM
        return _clone_and_start(c, s, c.node_for(index))
    where = vm["node"]
    lock = c.pve.vm_config(where, e.vmid).get("lock")
    if lock:
        return replace(
            e,
            node=where,
            error=(
                f"{kind}: still running ({lock} lock on VM {e.vmid}); rerun later to finish. "
                f"If PVE runs no task for it, clear the lock with: qm unlock {e.vmid}"
            ),
        )
    target = where
    if c.cfg.pve.clone_storage and where == c.cloner.template_node:
        target = c.node_for(index)
        if target != where:
            with c.placing:
                failed = _migrate(c, e.vmid, where, target)
            if failed is not None:
                return replace(e, node=failed[0], error=failed[1])
    password = e.vm_password or _password()
    return _setup(c, s, roster.Entry(s.name, e.vmid, target, "", "", "", password))


def _start(c: _Class, node: str, vmid: int) -> None:
    """Start once more when PVE trips over its own mkdir on NFS (parallel clones)."""
    try:
        c.pve.wait_task(c.pve.start(node, vmid))
    except PveError as e:
        if "File exists" not in str(e):
            raise
        c.sleep(2)
        c.pve.wait_task(c.pve.start(node, vmid))


def _setup(c: _Class, s: Student, e: roster.Entry) -> roster.Entry:
    """Apply the student's cloud-init, sizing and tags to a cloned VM and start it."""
    name = vm_name(c.cd.name, s)
    want = size_bytes(s.disk)
    started = roster.Entry(s.name, e.vmid, e.node, "", "", "", e.vm_password)
    try:
        c.pve.set_config(
            e.node,
            e.vmid,
            ciuser=VM_USER,
            cipassword=e.vm_password,
            ipconfig0="ip=dhcp",
            ciupgrade=0,
            cores=s.cores,
            memory=s.memory,
            balloon=s.balloon,
            tags=_tags(c.cd, s),
        )
        if want > c.template_disk:
            resize = c.pve.resize(e.node, e.vmid, "scsi0", s.disk)
            if resize:
                c.pve.wait_task(resize)
        _start(c, e.node, e.vmid)
    except PveError as err:
        return replace(started, error=f"vm setup: {err}")
    c.log(f"{name}: VM {e.vmid} on {e.node} started, waiting for an address")
    return started


def _connect(c: _Class, s: Student, e: roster.Entry, *, resume: bool) -> roster.Entry:
    """Fetch the address and create the Guacamole user and connections for a started VM."""
    name = vm_name(c.cd.name, s)
    login = guac_user(c.cd.name, s.name)
    ip = (
        e.ip
        if e.ip and e.ip != "unknown"
        else c.pve.agent_ipv4(e.node, e.vmid, timeout=AGENT_TIMEOUT)
    )
    if not ip:
        why = (
            f"guest agent reported no IPv4 address within {AGENT_TIMEOUT}s; check the VM console, "
            f"then rerun `tklab create class` for {c.cd.name} to finish this student"
        )
        return roster.Entry(s.name, e.vmid, e.node, "unknown", "", "", e.vm_password, why)
    guac_password = _password()
    try:
        try:
            c.guac.create_user(login, guac_password)
        except GuacError as err:
            # on a rerun the user may exist from the failed attempt; keep whatever password
            # the roster has for it (a fresh create treats the clash as the error it is)
            if not resume or "already exists" not in str(err):
                raise
            guac_password = e.guac_password
        existing = {x["name"] for x in c.guac.group_connections(c.group_id)}
        ids = []
        for kind, params in (("SSH", SSH_PARAMS), ("Browser", RDP_PARAMS)):
            conn_name = f"{c.cd.name}-{s.name} {kind}"
            if conn_name in existing:
                continue
            proto = "ssh" if kind == "SSH" else "rdp"
            ids.append(
                c.guac.create_connection(
                    c.group_id, conn_name, proto, params(ip, VM_USER, e.vm_password)
                )
            )
        c.guac.grant(login, connections=ids, groups=[c.group_id])
    except GuacError as err:
        why = f"guacamole: {err}"
        return roster.Entry(s.name, e.vmid, e.node, ip, login, "", e.vm_password, why)
    c.log(f"{name}: {ip}, Guacamole user {login}")
    return roster.Entry(s.name, e.vmid, e.node, ip, login, guac_password, e.vm_password)


def _k8s(c: _Class, s: Student, e: roster.Entry, *, rerun: bool, retag: bool) -> roster.Entry:
    """Build the tk8s cluster inside a connected VM through the guest agent; keeps e's secrets.
    Any resumed student (`retag`) first gets the tag rewritten, since the instructor may have
    changed the value since the clone. A rerun of the cluster step itself (the roster says
    `k8s:`) repeats the same tkctl create, which resumes; when the tag shows init_cluster (or
    the file's content) changed since, the command deletes the previous attempt's cluster
    first, since tkctl would resume the old one with its old values."""
    name = vm_name(c.cd.name, s)
    assert s.init_cluster is not None

    def outcome(why: str) -> roster.Entry:  # the entry keeps its address, login and secrets
        return replace(e, error=why)

    text = None
    cluster = "tk8s"
    if classdef.is_file(s.init_cluster):
        try:
            text = Path(s.init_cluster).read_text()
        except OSError as err:
            return outcome(f"k8s: cannot read {s.init_cluster}: {err}")
        found = classdef.cluster_name(text)  # checked by classdef, but the file may have changed
        if found is None:
            return outcome(
                f"k8s: cannot read the cluster name from {s.init_cluster}; "
                "keep name: under metadata:"
            )
        cluster = found
    fresh = False
    if rerun:  # the tag still says what the failed attempt was asked to build
        try:
            vms = c.pve.pool_vms(c.cfg.pve.pool)
            vm: dict = next((v for v in vms if v.get("vmid") == e.vmid), {})
        except PveError as err:
            return outcome(f"k8s: {err}")
        built = next((t for t in tags(vm) if t == "k8s" or t.startswith("k8s-")), None)
        fresh = built != _k8s_tag(s.init_cluster, text)
    with c.k8s_slot(e.node):
        try:
            if text is not None:
                c.pve.agent_file_write(e.node, e.vmid, f"{K8S_FILE}.next", text)
            command = k8s_command(
                s.init_cluster, cluster, rerun=rerun, fresh=fresh, wait_scale=c.cd.wait_scale
            )
            pid = c.pve.agent_exec(e.node, e.vmid, command)
            limit = k8s_timeout(c.cd.wait_scale)
            elapsed = 0
            while True:
                status = c.pve.agent_exec_status(e.node, e.vmid, pid)
                if status.get("exited"):
                    break
                if elapsed >= limit:
                    break
                c.sleep(K8S_POLL)
                elapsed += K8S_POLL
            code = int(status.get("exitcode", 1)) if status.get("exited") else None
            # the tag names what this command builds once it holds the lock (whatever it
            # exits with); before that, the VM still holds what the tag says
        except PveError as err:
            return outcome(f"k8s: {err}")
        if code != K8S_BUSY and (retag or text is not None):
            try:
                c.pve.set_config(e.node, e.vmid, tags=_tags(c.cd, s, text))
            except PveError as err:  # the build stands; a rerun without the tag rebuilds
                c.log(f"{name}: could not update the k8s tag: {err}")
    if code is None:
        return outcome(f"k8s: still running after {limit}s, see {K8S_LOG} in the VM")
    if rerun and code == K8S_BUSY:
        return outcome(
            f"k8s: the previous attempt is still running in the VM (see {K8S_LOG}); "
            "rerun when it is done"
        )
    if code:
        return outcome(f"k8s: exit {code}, see {K8S_LOG} in the VM")
    c.log(f"{name}: tk8s cluster ready")
    return outcome("")  # a rerun arrives here carrying the previous attempt's error


def _provision_one(
    c: _Class, index: int, s: Student, previous: roster.Entry | None
) -> roster.Entry:
    current = previous
    try:
        if previous is not None and not previous.error:
            return previous
        if previous is not None and previous.vmid:
            e = previous
            if previous.error.startswith("k8s:"):
                if s.init_cluster is None:  # the instructor dropped the cluster for this student
                    c.pve.set_config(e.node, e.vmid, tags=_tags(c.cd, s))
                    return replace(e, error="")
                return _k8s(c, s, previous, rerun=True, retag=True)
            if previous.error.startswith("vm setup"):
                current = e = _setup(c, s, previous)
                if e.error:
                    return e
            elif previous.error.startswith(("clone:", "migrate:")) or not previous.vm_password:
                # never straight to connect: a VM without a password was never set up, and it
                # may not be on its node yet
                current = e = _resume_placement(c, s, index, previous)
                if e.error:
                    return e
        else:
            current = e = _clone_and_start(c, s, c.node_for(index))
            if e.error:
                return e
        current = e = _connect(c, s, e, resume=previous is not None)
        if e.error or s.init_cluster is None:
            return e
        return _k8s(c, s, e, rerun=False, retag=previous is not None)
    except Exception as err:  # one student's surprise must not sink the class
        why = f"unexpected {type(err).__name__}: {err}"
        if current is None:
            return roster.Entry(s.name, 0, c.node_for(index), "", "", "", error=why)
        # keep what the roster already knows (address, login, passwords): the rerun needs them
        return replace(current, error=why)


def create(
    cd: ClassDef, cfg: Config, pve, guac, *, parallel: int = 5, log=print
) -> list[roster.Entry]:
    """Provision every student; failures are recorded per entry and never stop the others.

    Rerunning for a class that already has a roster resumes: finished students are kept,
    failed ones are redone from where they stopped.
    """
    existing = _class_vms(cfg, pve, cd.name)
    path = roster.path(cd.name)
    previous: dict[str, roster.Entry] = {}
    if path.exists():
        previous = {e.student: e for e in roster.read(path)}
    elif existing:
        raise ProvisionError(
            f"class {cd.name} already has {len(existing)} VM(s) in pool {cfg.pve.pool} and no "
            f"roster at {path}; delete the class first"
        )
    c = _Class(cd, cfg, pve, guac, log)
    # a seat's VMID stays its own while the roster names it, even when PVE does not show it
    c.cloner.taken.update(e.vmid for e in previous.values() if e.vmid)
    with ThreadPoolExecutor(max_workers=parallel) as ex:
        entries = list(
            ex.map(
                lambda item: _provision_one(c, item[0], item[1], previous.get(item[1].name)),
                enumerate(cd.students),
            )
        )
    roster.write(path, entries)
    return entries


def _class_vms(cfg: Config, pve, class_name: str) -> list[dict]:
    """VMs of a class: tagged, or merely named (a clone whose set_config never ran)."""
    prefix = f"lab-{class_name}-"
    tag = f"class-{class_name}"
    vms = [
        v
        for v in pve.pool_vms(cfg.pve.pool)
        if tag in tags(v) or str(v.get("name", "")).startswith(prefix)
    ]
    return sorted(vms, key=lambda v: v["vmid"])


def _student_of(vm: dict, class_name: str) -> str:
    return vm["name"].removeprefix(f"lab-{class_name}-")


def destroy(class_name: str, cfg: Config, pve, guac, *, log=print) -> list[str]:
    """Remove the class's VMs, Guacamole objects and roster; returns what could not be removed."""
    failures: list[str] = []
    vms = _class_vms(cfg, pve, class_name)
    gid = guac.find_group(class_name)
    p = roster.path(class_name)
    if not vms and not gid and not p.exists():
        return [
            f"no class {class_name}: no VMs in pool {cfg.pve.pool}, no Guacamole group, no roster"
        ]
    for v in vms:
        try:
            if pve.status(v["node"], v["vmid"]) == "running":
                pve.wait_task(pve.stop(v["node"], v["vmid"]))
            pve.wait_task(pve.delete(v["node"], v["vmid"]))
            log(f"{v['name']}: VM {v['vmid']} deleted")
        except PveError as e:
            failures.append(f"{v['name']}: {e}")
    if gid:
        for c in guac.group_connections(gid):
            try:
                guac.delete_connection(c["identifier"])
            except GuacError as e:
                failures.append(f"connection {c['name']}: {e}")
        students = {_student_of(v, class_name) for v in vms}
        if p.exists():
            students |= {e.student for e in roster.read(p)}
        for student in sorted(students):
            login = guac_user(class_name, student)
            try:
                guac.delete_user(login)
            except GuacError as e:
                if e.status != 404:
                    failures.append(f"user {login}: {e}")
        try:
            guac.delete_group(gid)
        except GuacError as e:
            failures.append(f"group {class_name}: {e}")
    if p.exists():
        p.unlink()
    return failures


def list_classes(cfg: Config, pve) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for v in sorted(pve.pool_vms(cfg.pve.pool), key=lambda v: v["vmid"]):
        cls = _tag_value(v, "class-")
        if not cls:
            m = re.match(r"^lab-([a-z][a-z0-9-]{0,15})-", str(v.get("name", "")))
            cls = m.group(1) if m else None
        if not cls:
            continue
        row = {
            "vmid": v["vmid"],
            "name": v["name"],
            "node": v["node"],
            "status": v["status"],
            "expires": _tag_value(v, "expires-") or "",
        }
        out.setdefault(cls, []).append(row)
    return out


def expired(cfg: Config, pve, today: date) -> list[str]:
    names = []
    for cls, vms in list_classes(cfg, pve).items():
        exp = next((v["expires"] for v in vms if v["expires"]), "")
        if exp and date.fromisoformat(exp) < today:
            names.append(cls)
    return names


def describe(class_name: str, cfg: Config, pve) -> ClassDef:
    """Rebuild the class definition from the VMs that carry its tag or name."""
    vms = _class_vms(cfg, pve, class_name)
    if not vms:
        raise ProvisionError(f"no class {class_name} in pool {cfg.pve.pool}")
    students = []
    exp = None
    nodes = set()
    for v in vms:
        c = pve.vm_config(v["node"], v["vmid"])
        students.append(
            Student(
                _student_of(v, class_name),
                int(c.get("cores", cfg.vm.cores)),
                int(c.get("memory", cfg.vm.memory)),
                int(c.get("balloon", cfg.vm.balloon)),
                _disk_size(c, cfg.vm.disk),
                init_cluster=init_cluster_of(v),
            )
        )
        e = _tag_value(v, "expires-")
        exp = date.fromisoformat(e) if e else exp
        nodes.add(v["node"])
    node = nodes.pop() if len(nodes) == 1 else None
    return ClassDef(class_name, tuple(students), exp, node)
