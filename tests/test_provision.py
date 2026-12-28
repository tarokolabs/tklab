import threading
import time
from dataclasses import replace
from datetime import date

import pytest

from tklab import classdef, provision, roster
from tklab.pve import PveError

from .fakes import FakeGuac, FakePve, make_cfg

_BASE = make_cfg(token_id="lab@pve!t", storage="nas-iscsi-lvm", build_token_id=None)
CFG = replace(
    _BASE,
    guacamole=replace(_BASE.guacamole, username="svc"),
    template=replace(
        _BASE.template, image_url="u", image_sha512="s", tk8s_version="main", k8s=None
    ),
)
QUIET = {"log": lambda *_: None}


def student(name):
    return classdef.Student(name, 8, 24576, 8192, "60G")


def cd(names, expires="2026-10-20", name="k8s-101"):
    exp = date.fromisoformat(expires) if expires else None
    return classdef.ClassDef(name, tuple(student(n) for n in names), exp, None)


def test_size_parsing():
    assert provision.size_bytes("60G") == 60 * 1024**3
    assert provision.size_bytes("512M") == 512 * 1024**2 and provision.size_bytes("1T") == 1024**4
    with pytest.raises(ValueError):
        provision.size_bytes("big")


def test_guac_user_rule():
    assert provision.guac_user("k8s-101", "alice") == "alice"
    assert provision.guac_user("k8s-101", "07") == "k8s-101-07"


def test_create_provisions_vm_and_two_connections_per_student():
    pve = FakePve(used={3100}, ips={"lab-k8s-101-alice": "192.168.1.77"})
    guac = FakeGuac()
    entries = provision.create(cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    (e,) = entries
    assert (e.vmid, e.ip, e.guac_user, e.error) == (3101, "192.168.1.77", "alice", "")
    # clone is posted to the template's node and lands on the picked node
    assert ("clone", "pve-node6", 3101, "lab-k8s-101-alice", "pve-node7", False, None) in pve.calls
    # the clone task is waited on the template's node (the UPID carries it), before set_config
    waits = [c[1] for c in pve.calls if c[0] == "wait"]
    assert waits[0] == "UPID:pve-node6:clone-3101"
    first_wait = next(i for i, c in enumerate(pve.calls) if c[0] == "wait")
    assert first_wait < next(i for i, c in enumerate(pve.calls) if c[0] == "config")
    kv = next(c[2] for c in pve.calls if c[0] == "config" and c[1] == 3101)
    assert kv["ciuser"] == "tk" and kv["ipconfig0"] == "ip=dhcp" and kv["ciupgrade"] == 0
    assert e.vm_password == kv["cipassword"]
    assert not any(c[0] == "resize" for c in pve.calls)  # 60G equals the template disk
    assert len(kv["cipassword"]) >= 16
    assert kv["tags"] == "lab;class-k8s-101;expires-2026-10-20"
    assert kv["cores"] == 8 and kv["memory"] == 24576 and kv["balloon"] == 8192
    assert pve.vms[3101]["status"] == "running"
    assert guac.users["alice"] == e.guac_password
    names = sorted(c["name"] for c in guac.connections.values())
    assert names == ["k8s-101-alice Browser", "k8s-101-alice SSH"]
    rdp = next(c for c in guac.connections.values() if c["protocol"] == "rdp")
    assert rdp["parameters"]["hostname"] == "192.168.1.77"
    assert rdp["parameters"]["username"] == "tk"
    assert rdp["parameters"]["password"] == kv["cipassword"]
    assert guac.grants["alice"] == set(guac.connections)
    p = roster.path("k8s-101")
    assert roster.read(p) == entries
    assert oct(p.stat().st_mode & 0o777) == "0o600"


def test_create_uses_class_prefixed_guac_user_for_numbered_students():
    pve, guac = FakePve(), FakeGuac()
    (e,) = provision.create(cd(["01"]), CFG, pve, guac, parallel=1, **QUIET)
    assert e.guac_user == "k8s-101-01" and "k8s-101-01" in guac.users
    assert sorted(c["name"] for c in guac.connections.values()) == [
        "k8s-101-01 Browser",
        "k8s-101-01 SSH",
    ]


def test_create_continues_past_failures_and_reports_them():
    pve = FakePve(fail_clone_for={"lab-k8s-101-bob"}, agent_timeout_for={"lab-k8s-101-carol"})
    guac = FakeGuac(fail_user_for={"dave"})
    names = ["alice", "bob", "carol", "dave"]
    entries = provision.create(cd(names), CFG, pve, guac, parallel=2, **QUIET)
    by = {e.student: e for e in entries}
    assert [e.student for e in entries] == names
    assert by["alice"].error == ""
    assert "clone failed" in by["bob"].error and by["bob"].vmid == 0
    assert by["carol"].ip == "unknown" and "guest agent" in by["carol"].error
    assert "carol" not in guac.users
    assert by["dave"].ip and "Username already exists" in by["dave"].error
    assert by["dave"].vmid in pve.vms
    assert len(roster.read(roster.path("k8s-101"))) == 4


def test_create_never_reuses_a_vmid_across_parallel_students():
    # next_vmid never reserves and in-flight clones are invisible to the token, so the
    # allocator must remember what it handed out; a taken id from the API is also remembered
    pve, guac = FakePve(), FakeGuac()
    real_clone = pve.clone
    seen = []

    def clone(node, template, newid, name, pool, target, **kw):
        seen.append(newid)
        if newid == 3101 and seen.count(3101) == 1:
            raise PveError(500, "newid: unable to create VM 3101: config file already exists")
        return real_clone(node, template, newid, name, pool, target, **kw)

    pve.clone = clone
    names = ["a", "b", "c", "d", "e"]
    entries = provision.create(cd(names), CFG, pve, guac, parallel=5, **QUIET)
    assert [e.error for e in entries] == [""] * 5
    assert sorted(e.vmid for e in entries) == [3100, 3102, 3103, 3104, 3105]


def test_create_spreads_auto_node_round_robin():
    pve, guac = FakePve(nodes=("pve-node8", "pve-node7")), FakeGuac()
    entries = provision.create(cd(["a", "b", "c"]), CFG, pve, guac, parallel=1, **QUIET)
    assert [e.node for e in entries] == ["pve-node8", "pve-node7", "pve-node8"]
    assert not any(c[0] == "storage_avail" for c in pve.calls)


def test_create_grows_disk_when_the_class_asks_for_more_and_refuses_shrink():
    pve, guac = FakePve(), FakeGuac()
    big = classdef.ClassDef("k8s-101", (classdef.Student("a", 8, 24576, 8192, "100G"),), None, None)
    (e,) = provision.create(big, CFG, pve, guac, parallel=1, **QUIET)
    assert e.error == "" and ("resize", e.vmid, "scsi0", "100G") in pve.calls
    small = classdef.ClassDef(
        "k8s-102", (classdef.Student("a", 8, 24576, 8192, "20G"),), None, None
    )
    (e,) = provision.create(small, CFG, pve, guac, parallel=1, **QUIET)
    assert "smaller than the template" in e.error and e.vmid == 0
    assert not any(v["name"] == "lab-k8s-102-a" for v in pve.vms.values())


def test_create_refuses_an_existing_class_without_roster():
    pve, guac = FakePve(), FakeGuac()
    provision.create(cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    roster.path("k8s-101").unlink()
    with pytest.raises(provision.ProvisionError, match="already has 1 VM"):
        provision.create(cd(["alice", "bob"]), CFG, pve, guac, parallel=1, **QUIET)


def test_create_resumes_failed_students_from_the_roster():
    pve = FakePve(fail_clone_for={"lab-k8s-101-bob"}, agent_timeout_for={"lab-k8s-101-carol"})
    guac = FakeGuac(fail_user_for={"dave"})
    names = ["alice", "bob", "carol", "dave"]
    first = provision.create(cd(names), CFG, pve, guac, parallel=1, **QUIET)
    assert sum(1 for e in first if e.error) == 3
    # the world got better: bob's clone works, carol's agent answers, dave's user can be created
    pve.fail_clone_for.clear()
    pve.agent_timeout_for.clear()
    guac.fail_user_for.clear()
    again = provision.create(cd(names), CFG, pve, guac, parallel=1, **QUIET)
    by = {e.student: e for e in again}
    assert [e.error for e in again] == [""] * 4
    assert by["alice"] == first[0]  # untouched: same VM, same passwords
    assert by["carol"].vmid == first[2].vmid and by["carol"].ip == "192.168.1.100"
    assert by["carol"].vm_password == first[2].vm_password
    assert by["dave"].vmid == first[3].vmid and "dave" in guac.users
    assert sorted(v["name"] for v in pve.vms.values()) == [f"lab-k8s-101-{n}" for n in names]
    assert len([c for c in pve.calls if c[0] == "clone"]) == 5  # 4 first + 1 for bob
    assert roster.read(roster.path("k8s-101")) == again


def test_create_records_unexpected_errors_per_student():
    pve, guac = FakePve(), FakeGuac()

    def boom(node, vmid, timeout=300):
        raise TimeoutError("read timed out")

    pve.agent_ipv4 = boom
    (e,) = provision.create(cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert "read timed out" in e.error and e.vmid == 3100
    assert roster.read(roster.path("k8s-101")) == [e]


def test_create_uses_fixed_node_when_configured():
    pve, guac = FakePve(), FakeGuac()
    fixed = classdef.ClassDef("k8s-101", (student("alice"),), None, "pve-node9")
    (e,) = provision.create(fixed, CFG, pve, guac, parallel=1, **QUIET)
    assert e.node == "pve-node9"
    assert ("clone", "pve-node6", 3100, "lab-k8s-101-alice", "pve-node9", False, None) in pve.calls
    assert next(c[2] for c in pve.calls if c[0] == "config")["tags"] == "lab;class-k8s-101"


def test_create_reports_a_pve_error_before_any_student(tmp_path):
    pve, guac = FakePve(), FakeGuac()

    def vm_node(vmid):
        raise PveError(403, "GET /cluster/resources: Permission check failed")

    pve.vm_node = vm_node
    with pytest.raises(PveError, match="Permission check failed"):
        provision.create(cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert not roster.path("k8s-101").exists()


def test_destroy_removes_only_this_class_and_tolerates_partial_state():
    pve, guac = FakePve(), FakeGuac()
    (alice,) = provision.create(cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    (zed,) = provision.create(cd(["zed"], None, "k8s-102"), CFG, pve, guac, parallel=1, **QUIET)
    # a half-provisioned student: the clone finished but set_config never ran, so no tags,
    # and no Guacamole objects; the name is the only mark
    pve.vms[3150] = {
        "vmid": 3150,
        "name": "lab-k8s-101-ghost",
        "node": "pve-node7",
        "pool": "lab",
        "status": "running",
        "tags": "",
        "cores": 8,
        "memory": 1,
        "balloon": 1,
        "disk": "60G",
    }
    failures = provision.destroy("k8s-101", CFG, pve, guac, **QUIET)
    assert failures == []
    assert sorted(pve.deleted) == [alice.vmid, 3150] and zed.vmid in pve.vms
    assert "alice" not in guac.users and "zed" in guac.users
    assert "k8s-101" not in guac.groups and "k8s-102" in guac.groups
    assert [c["name"] for c in guac.connections.values()] == [
        "k8s-102-zed SSH",
        "k8s-102-zed Browser",
    ]
    assert not roster.path("k8s-101").exists()


def test_destroy_unknown_class_is_an_error():
    failures = provision.destroy("nope", CFG, FakePve(), FakeGuac(), **QUIET)
    assert failures == ["no class nope: no VMs in pool lab, no Guacamole group, no roster"]


def test_destroy_cleans_guacamole_group_when_every_clone_failed():
    pve = FakePve(fail_clone_for={"lab-k8s-101-alice"})
    guac = FakeGuac()
    provision.create(cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert "k8s-101" in guac.groups and roster.path("k8s-101").exists()
    assert provision.destroy("k8s-101", CFG, pve, guac, **QUIET) == []
    assert "k8s-101" not in guac.groups and not roster.path("k8s-101").exists()


def test_destroy_reports_pve_failures_and_keeps_going():
    pve, guac = FakePve(), FakeGuac()
    provision.create(cd(["alice", "bob"]), CFG, pve, guac, parallel=1, **QUIET)
    real_delete = pve.delete

    def delete(node, vmid):
        if vmid == 3100:
            raise PveError(500, "storage busy")
        return real_delete(node, vmid)

    pve.delete = delete
    failures = provision.destroy("k8s-101", CFG, pve, guac, **QUIET)
    assert failures == ["lab-k8s-101-alice: PVE 500: storage busy"]
    assert pve.deleted == [3101] and not guac.users and not guac.groups


def test_list_and_expired_and_describe():
    pve, guac = FakePve(), FakeGuac()
    provision.create(cd(["alice", "bob"], "2026-01-01"), CFG, pve, guac, parallel=1, **QUIET)
    pve.vms[100] = {
        "vmid": 100,
        "name": "other",
        "node": "n",
        "pool": "lab",
        "status": "running",
        "tags": "",
    }
    pve.vms[3150] = {
        "vmid": 3150,
        "name": "lab-k8s-101-ghost",
        "node": "pve-node7",
        "pool": "lab",
        "status": "stopped",
        "tags": "",
        "cores": 8,
        "memory": 24576,
        "balloon": 8192,
        "disk": "60G",
    }
    classes = provision.list_classes(CFG, pve)
    assert list(classes) == ["k8s-101"]
    assert [v["name"] for v in classes["k8s-101"]] == [
        "lab-k8s-101-alice",
        "lab-k8s-101-bob",
        "lab-k8s-101-ghost",  # untagged but named: listed so it can be deleted
    ]
    assert classes["k8s-101"][0]["expires"] == "2026-01-01"
    assert provision.expired(CFG, pve, date(2026, 9, 28)) == ["k8s-101"]
    assert provision.expired(CFG, pve, date(2026, 1, 1)) == []
    back = provision.describe("k8s-101", CFG, pve)
    assert [s.name for s in back.students] == ["alice", "bob", "ghost"]
    assert back.expires == date(2026, 1, 1) and back.node == "pve-node7"
    assert back.students[0] == student("alice")


def test_describe_unknown_class_raises():
    with pytest.raises(provision.ProvisionError, match="no class nope"):
        provision.describe("nope", CFG, FakePve())


def test_describe_leaves_node_unset_when_a_class_spans_nodes():
    pve, guac = FakePve(nodes=("n1", "n2")), FakeGuac()
    provision.create(cd(["a", "b"]), CFG, pve, guac, parallel=1, **QUIET)
    assert provision.describe("k8s-101", CFG, pve).node is None


def test_start_retries_once_on_pve_nfs_mkdir_race(monkeypatch):
    # PVE's start regenerates the cloud-init disk and races its own mkdir on NFS when several
    # clones land at once ("mkdir …/images/3103: File exists"); a second start goes through
    monkeypatch.setattr(provision.time, "sleep", lambda s: None)
    pve, guac = FakePve(), FakeGuac()
    real_start = pve.start
    attempts = []

    def start(node, vmid):
        attempts.append(vmid)
        if len(attempts) == 1:
            raise PveError(
                500, "task UPID:x failed: mkdir /mnt/pve/nas-nfs/images/3100: File exists"
            )
        return real_start(node, vmid)

    pve.start = start
    (e,) = provision.create(cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert e.error == "" and attempts == [3100, 3100] and pve.vms[3100]["status"] == "running"


def test_resume_redoes_setup_for_a_student_whose_vm_never_started():
    pve, guac = FakePve(), FakeGuac()
    real_start = pve.start
    pve.start = lambda node, vmid: (_ for _ in ()).throw(PveError(500, "no free memory"))
    (first,) = provision.create(cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert first.error.startswith("vm setup") and first.vmid == 3100 and first.vm_password
    assert pve.vms[3100]["status"] == "stopped"
    pve.start = real_start
    (again,) = provision.create(cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert again.error == "" and again.vmid == 3100 and again.vm_password == first.vm_password
    configs = [c for c in pve.calls if c[0] == "config" and c[1] == 3100]
    assert len(configs) == 2 and configs[1][2]["cipassword"] == first.vm_password
    assert pve.vms[3100]["status"] == "running" and "alice" in guac.users


def local_cfg():
    return replace(CFG, pve=replace(CFG.pve, clone_storage="local-lvm"))


def test_clone_storage_makes_full_clones_on_the_template_node_then_migrates():
    # PVE cannot clone onto another node's local storage: clone next to the template, then
    # move the stopped VM (disk included) to the node that was picked
    pve, guac = FakePve(), FakeGuac()
    (e,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert e.error == "" and e.node == "pve-node7"
    clone = ("clone", "pve-node6", 3100, "lab-k8s-101-alice", "pve-node6", True, "local-lvm")
    assert clone in pve.calls
    assert ("wait", "UPID:pve-node6:clone-3100", 1800) in pve.calls  # 60G at 30 s/GiB
    assert ("migrate", "pve-node6", 3100, "pve-node7") in pve.calls
    assert ("wait", "UPID:pve-node6:migrate-3100", 1800) in pve.calls
    names = [c[0] for c in pve.calls]
    assert names.index("migrate") < names.index("config")  # configured and started on the target
    assert pve.vms[3100]["node"] == "pve-node7"


def test_clone_storage_skips_the_migration_when_the_target_is_the_template_node():
    pve = FakePve(nodes=("pve-node6",))  # the template lives on pve-node6
    (e,) = provision.create(cd(["alice"]), local_cfg(), pve, FakeGuac(), parallel=1, **QUIET)
    assert e.error == "" and e.node == "pve-node6"
    assert not any(c[0] == "migrate" for c in pve.calls)


def test_migration_failure_is_reported_as_a_migrate_error():
    pve = FakePve()

    def migrate(node, vmid, target):
        raise PveError(500, "migration aborted: no route to host")

    pve.migrate = migrate
    (e,) = provision.create(cd(["alice"]), local_cfg(), pve, FakeGuac(), parallel=1, **QUIET)
    assert e.error.startswith("migrate: ") and "migration aborted" in e.error
    assert e.vmid == 3100 and e.node == "pve-node6"


def test_auto_node_prefers_free_local_space_and_skips_full_nodes():
    avail = {
        ("n-small", "local-lvm"): 10 * 2**30,  # below the floor: skipped
        ("n-mid", "local-lvm"): 100 * 2**30,
        ("n-big", "local-lvm"): 2000 * 2**30,
    }
    pve = FakePve(nodes=("n-small", "n-mid", "n-big"), avail=avail)
    entries = provision.create(
        cd(["a", "b", "c"]), local_cfg(), pve, FakeGuac(), parallel=1, **QUIET
    )
    assert [e.node for e in entries] == ["n-big", "n-mid", "n-big"]


def test_auto_node_fails_clearly_when_no_node_has_room():
    pve = FakePve(nodes=("n1",), avail={("n1", "local-lvm"): 1 * 2**30})
    with pytest.raises(provision.ProvisionError, match="local-lvm"):
        provision.create(cd(["a"]), local_cfg(), pve, FakeGuac(), parallel=1, **QUIET)


def test_auto_node_honours_the_allow_list():
    cfg = replace(CFG, pve=replace(CFG.pve, nodes=("pve-node8", "pve-node9", "pve-offline")))
    pve = FakePve(nodes=("pve-node5", "pve-node8", "pve-node9"))
    entries = provision.create(cd(["a", "b", "c"]), cfg, pve, FakeGuac(), parallel=1, **QUIET)
    assert [e.node for e in entries] == ["pve-node8", "pve-node9", "pve-node8"]


def test_auto_node_allow_list_with_no_online_member_is_an_error():
    cfg = replace(CFG, pve=replace(CFG.pve, nodes=("pve-node9",)))
    with pytest.raises(provision.ProvisionError, match="pve-node9"):
        provision.create(
            cd(["a"]), cfg, FakePve(nodes=("pve-node5",)), FakeGuac(), parallel=1, **QUIET
        )


def k8s_cd(names, init_cluster="default", **kw):
    c = cd(names, **kw)
    students = tuple(replace(s, init_cluster=init_cluster) for s in c.students)
    return classdef.ClassDef(c.name, students, c.expires, c.node)


def script_of(call):
    return call[2][2]


def execs(pve):
    return [c for c in pve.calls if c[0] == "exec"]


def test_k8s_runs_tkctl_as_the_student_in_each_vm_after_connecting():
    pve, guac = FakePve(), FakeGuac()
    entries = provision.create(k8s_cd(["alice", "bob"]), CFG, pve, guac, parallel=2, **QUIET)
    assert [e.error for e in entries] == ["", ""]
    assert sorted(c[1] for c in execs(pve)) == [3100, 3101]
    (_, _, command) = execs(pve)[0]
    assert command[:2] == ["/bin/bash", "-c"]
    script = command[2]
    assert "runuser -u tk" in script
    assert (
        "tkctl create cluster tk8s && tkctl use cluster tk8s && tkctl verify cluster tk8s" in script
    )
    assert "> /var/log/tklab-k8s.log 2>&1" in script
    # per VM, the cluster is only attempted once the VM is configured and connected; students
    # run in parallel, so another student's config may well land after this one's exec
    for vmid in (3100, 3101):
        config_at = next(i for i, c in enumerate(pve.calls) if c[0] == "config" and c[1] == vmid)
        exec_at = next(i for i, c in enumerate(pve.calls) if c[0] == "exec" and c[1] == vmid)
        assert config_at < exec_at
    # the VM carries a tag so describe can rebuild the definition
    assert "k8s-default" in pve.vms[3100]["tags"].split(";")


def test_k8s_off_never_execs_and_leaves_no_tag():
    pve, guac = FakePve(), FakeGuac()
    provision.create(cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert execs(pve) == []
    assert not any(t.startswith("k8s") for t in pve.vms[3100]["tags"].split(";"))


def test_k8s_failure_is_recorded_and_only_that_step_is_redone_on_rerun():
    pve = FakePve(k8s_exit_for={"lab-k8s-101-alice": 1}, ips={"lab-k8s-101-alice": "10.0.0.5"})
    guac = FakeGuac()
    (e,) = provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert e.error == "k8s: exit 1, see /var/log/tklab-k8s.log in the VM"
    assert e.ip == "10.0.0.5" and e.guac_user == "alice" and e.guac_password and e.vm_password
    saved = roster.read(roster.path("k8s-101"))[0]
    assert saved.error.startswith("k8s:") and saved.guac_password == e.guac_password
    pve.k8s_exit_for.clear()
    before = len(pve.calls)
    (again,) = provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert again.error == "" and again.guac_password == e.guac_password and again.ip == "10.0.0.5"
    assert [c[0] for c in pve.calls[before:]] == ["exec", "config"]
    again_script = script_of(execs(pve)[-1])
    # same init_cluster as last time: tkctl picks up from the phase that failed
    assert "|| tkctl create cluster tk8s; } && " in again_script and "delete" not in again_script
    assert len(guac.users) == 1 and len(guac.connections) == 2


def test_k8s_times_out_and_says_so(monkeypatch):
    monkeypatch.setattr(provision.time, "sleep", lambda s: None)
    pve, guac = FakePve(k8s_hold=threading.Event()), FakeGuac()  # never set: never exits
    (e,) = provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert e.error == (
        f"k8s: still running after {provision.K8S_TIMEOUT}s, see /var/log/tklab-k8s.log in the VM"
    )


def test_k8s_runs_at_most_two_clusters_per_node_at_once(monkeypatch):
    monkeypatch.setattr(provision, "K8S_POLL", 0.01)
    hold = threading.Event()
    pve, guac = FakePve(k8s_hold=hold), FakeGuac()
    result = []
    worker = threading.Thread(
        target=lambda: result.extend(
            provision.create(k8s_cd(["a", "b", "c", "d"]), CFG, pve, guac, parallel=4, **QUIET)
        )
    )
    worker.start()
    deadline = time.monotonic() + 5
    while len(execs(pve)) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.1)  # give a third exec every chance to slip through
    assert len(execs(pve)) == 2 and pve.inflight == {"pve-node7": 2}
    hold.set()
    worker.join(5)
    assert [e.error for e in result] == [""] * 4 and pve.max_inflight == {"pve-node7": 2}


def test_describe_reads_the_k8s_tag_back():
    pve, guac = FakePve(), FakeGuac()
    provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert provision.describe("k8s-101", CFG, pve).students[0].init_cluster == "default"
    provision.create(cd(["bob"], name="k8s-102"), CFG, pve, guac, parallel=1, **QUIET)
    assert provision.describe("k8s-102", CFG, pve).students[0].init_cluster is None


def test_k8s_command_three_forms_and_rerun():
    plain = provision.k8s_command("default", "tk8s", rerun=False)[2]
    assert plain.startswith("exec 9>/run/tklab-k8s.lock; flock -n 9 || exit 75; ")
    assert "|| exit 75; /usr/sbin/runuser -u tk -- bash -lc '" in plain
    inner = "'tkctl create cluster tk8s && tkctl use cluster tk8s && tkctl verify cluster tk8s'"
    assert inner in plain and plain.endswith("> /var/log/tklab-k8s.log 2>&1")
    preset = provision.k8s_command("ha", "tk8s", rerun=False)[2]
    assert "tk8s --preset ha && tkctl use cluster tk8s" in preset
    f = provision.k8s_command("/tmp/x.yaml", "demo", rerun=False)[2]
    assert (
        "; mv -f /var/lib/tklab/cluster.yaml.next /var/lib/tklab/cluster.yaml && "
        "chmod 0644 /var/lib/tklab/cluster.yaml && /usr/sbin/runuser -u tk -- "
    ) in f
    assert (
        "'tkctl create cluster -f /var/lib/tklab/cluster.yaml && tkctl use cluster demo && "
        "tkctl verify cluster demo'"
    ) in f
    again = provision.k8s_command("ha", "tk8s", rerun=True, fresh=True)[2]
    assert "'tkctl delete cluster tk8s --yes; tkctl create cluster tk8s --preset ha && " in again
    resumed = provision.k8s_command("ha", "tk8s", rerun=True)[2]
    assert "|| tkctl create cluster tk8s --preset ha; } && " in resumed
    assert "--yes" not in resumed
    assert "--yes" not in plain
    assert provision.k8s_command("ha", "tk8s", rerun=False)[:2] == ["/bin/bash", "-c"]


def test_k8s_preset_tags_the_vm_and_sends_no_file():
    pve, guac = FakePve(), FakeGuac()
    provision.create(k8s_cd(["alice"], "ha"), CFG, pve, guac, parallel=1, **QUIET)
    assert "k8s-ha" in pve.vms[3100]["tags"].split(";")
    assert not [c for c in pve.calls if c[0] == "file-write"]
    assert "--preset ha" in script_of(execs(pve)[0])


def test_k8s_file_is_written_before_exec_and_names_the_cluster(tmp_path):
    f = tmp_path / "demo.yaml"
    f.write_text("metadata:\n  name: demo\nspec: {}\n")
    pve, guac = FakePve(), FakeGuac()
    (e,) = provision.create(k8s_cd(["alice"], str(f)), CFG, pve, guac, parallel=1, **QUIET)
    assert e.error == ""
    kinds = [c[0] for c in pve.calls if c[0] in ("file-write", "exec")]
    assert kinds == ["file-write", "exec"]
    assert next(c for c in pve.calls if c[0] == "file-write") == (
        "file-write",
        3100,
        "/var/lib/tklab/cluster.yaml.next",
        f.read_text(),
    )
    assert "tkctl verify cluster demo" in script_of(execs(pve)[0])
    digest = provision.file_digest(f.read_text())
    assert f"k8s-file-{digest}" in pve.vms[3100]["tags"].split(";") and len(digest) == 12


def test_k8s_per_student_values_run_their_own_commands():
    c = cd(["a", "b", "c"])
    s = c.students
    students = (replace(s[0], init_cluster="ha"), s[1], replace(s[2], init_cluster="default"))
    mixed = classdef.ClassDef(c.name, students, c.expires, c.node)
    pve, guac = FakePve(), FakeGuac()
    provision.create(mixed, CFG, pve, guac, parallel=1, **QUIET)
    by_vm = {x[1]: script_of(x) for x in execs(pve)}
    assert set(by_vm) == {3100, 3102}
    assert "--preset ha" in by_vm[3100] and "--preset" not in by_vm[3102]
    assert not any(t.startswith("k8s") for t in pve.vms[3101]["tags"].split(";"))


def test_k8s_file_write_failure_is_a_k8s_error(tmp_path):
    f = tmp_path / "demo.yaml"
    f.write_text("metadata:\n  name: demo\n")
    pve = FakePve(fail_file_write_for={"lab-k8s-101-alice"})
    (e,) = provision.create(k8s_cd(["alice"], str(f)), CFG, pve, FakeGuac(), parallel=1, **QUIET)
    assert e.error == "k8s: PVE 403: no file-write" and execs(pve) == []


def test_k8s_rerun_resends_a_changed_file_and_deletes_first(tmp_path):
    """tkctl would resume the half-built old cluster and keep its old values."""
    f = tmp_path / "demo.yaml"
    f.write_text("metadata:\n  name: demo\n")
    pve = FakePve(k8s_exit_for={"lab-k8s-101-alice": 1})
    guac = FakeGuac()
    provision.create(k8s_cd(["alice"], str(f)), CFG, pve, guac, parallel=1, **QUIET)
    pve.k8s_exit_for.clear()
    f.write_text("metadata:\n  name: demo2\n")
    before = len(pve.calls)
    (again,) = provision.create(k8s_cd(["alice"], str(f)), CFG, pve, guac, parallel=1, **QUIET)
    assert again.error == ""
    assert [c[0] for c in pve.calls[before:]] == ["file-write", "exec", "config"]
    digest = provision.file_digest("metadata:\n  name: demo2\n")
    assert pve.calls[-1][2] == {"tags": f"lab;class-k8s-101;expires-2026-10-20;k8s-file-{digest}"}
    assert next(c for c in pve.calls[before:] if c[0] == "file-write") == (
        "file-write",
        3100,
        "/var/lib/tklab/cluster.yaml.next",
        "metadata:\n  name: demo2\n",
    )
    assert "tkctl delete cluster demo2 --yes; tkctl create cluster -f" in script_of(execs(pve)[-1])


def test_describe_rebuilds_init_cluster_per_student(tmp_path):
    f = tmp_path / "demo.yaml"
    f.write_text("metadata:\n  name: demo\n")
    pve, guac = FakePve(), FakeGuac()
    c = cd(["a", "b", "c", "d"])
    s = c.students
    students = (replace(s[0], init_cluster="ha"), s[1], s[2], replace(s[3], init_cluster=str(f)))
    mixed = classdef.ClassDef(c.name, students, c.expires, c.node)
    provision.create(mixed, CFG, pve, guac, parallel=1, **QUIET)
    pve.vms[3102]["tags"] += ";k8s"  # a VM from before this change: bare k8s tag
    back = provision.describe("k8s-101", CFG, pve)
    assert [x.init_cluster for x in back.students] == ["ha", None, "default", "cluster.yaml"]


def test_k8s_rerun_refuses_while_the_previous_build_still_runs():
    pve = FakePve(k8s_exit_for={"lab-k8s-101-alice": 1})
    guac = FakeGuac()
    (e,) = provision.create(k8s_cd(["alice"], "ha"), CFG, pve, guac, parallel=1, **QUIET)
    pve.k8s_exit_for["lab-k8s-101-alice"] = provision.K8S_BUSY
    (again,) = provision.create(k8s_cd(["alice"], "ha"), CFG, pve, guac, parallel=1, **QUIET)
    assert again.error == (
        "k8s: the previous attempt is still running in the VM (see /var/log/tklab-k8s.log); "
        "rerun when it is done"
    )
    assert again.guac_password == e.guac_password and again.ip == e.ip
    # every build holds a lock for as long as it runs; a rerun that cannot take it is busy
    for script in (script_of(execs(pve)[0]), script_of(pve.calls[-1])):
        assert "pgrep" not in script
        assert script.startswith("exec 9>/run/tklab-k8s.lock; flock -n 9 || exit 75; ")
        assert "' 9>&- > /var/log/tklab-k8s.log 2>&1" in script  # the build does not inherit it


def test_k8s_rerun_without_init_cluster_clears_the_error_and_keeps_secrets():
    pve = FakePve(k8s_exit_for={"lab-k8s-101-alice": 1})
    guac = FakeGuac()
    (e,) = provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert e.error.startswith("k8s:")
    before = len(pve.calls)
    (again,) = provision.create(cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert again.error == "" and again.guac_password == e.guac_password and again.ip == e.ip
    assert [c[0] for c in pve.calls[before:]] == ["config"]
    assert not any(t.startswith("k8s") for t in pve.vms[3100]["tags"].split(";"))


def test_k8s_unreadable_file_is_a_k8s_error_and_keeps_secrets(tmp_path):
    f = tmp_path / "demo.yaml"
    f.write_text("metadata:\n  name: demo\n")
    pve, guac = FakePve(), FakeGuac()
    c = k8s_cd(["alice"], str(f))
    f.unlink()  # validated earlier, gone by the time the VM is up
    (e,) = provision.create(c, CFG, pve, guac, parallel=1, **QUIET)
    assert e.error.startswith(f"k8s: cannot read {f}: ")
    assert e.ip and e.guac_user == "alice" and e.guac_password and execs(pve) == []


def test_unexpected_error_keeps_the_entry_fields(monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("surprise")

    monkeypatch.setattr(provision, "_k8s", boom)
    pve, guac = FakePve(), FakeGuac()
    (e,) = provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert e.error == "unexpected RuntimeError: surprise"
    assert e.ip == "192.168.1.100" and e.guac_user == "alice" and e.guac_password


def test_k8s_rerun_after_a_connect_failure_retags_with_the_current_value():
    pve = FakePve(agent_timeout_for={"lab-k8s-101-alice"})
    guac = FakeGuac()
    (e,) = provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert "no IPv4" in e.error and "k8s-default" in pve.vms[3100]["tags"].split(";")
    pve.agent_timeout_for.clear()
    (again,) = provision.create(k8s_cd(["alice"], "ha"), CFG, pve, guac, parallel=1, **QUIET)
    assert again.error == "" and "--preset ha" in script_of(execs(pve)[0])
    assert "k8s-ha" in pve.vms[3100]["tags"].split(";")


def test_k8s_file_whose_name_vanished_is_a_k8s_error_not_a_misnamed_cluster(tmp_path):
    f = tmp_path / "demo.yaml"
    f.write_text("metadata:\n  name: demo\n")
    pve, guac = FakePve(), FakeGuac()
    c = k8s_cd(["alice"], str(f))
    f.write_text("spec: {}\n")  # edited after validation: no metadata.name any more
    (e,) = provision.create(c, CFG, pve, guac, parallel=1, **QUIET)
    assert e.error == f"k8s: cannot read the cluster name from {f}; keep name: under metadata:"
    assert execs(pve) == [] and e.guac_password


def test_place_timeout_follows_the_disk_with_a_floor():
    assert provision.place_timeout(60 * 2**30) == 1800
    assert provision.place_timeout(12 * 2**30) == provision.FULL_CLONE_TIMEOUT


def test_full_clones_and_migrations_are_throttled_apart_from_parallel():
    """--parallel 8 must not put eight full clones and migrations on the template's node."""
    pve = FakePve(nodes=("pve-node5", "pve-node7"), place_delay=0.05)
    cfg = replace(local_cfg(), pve=replace(local_cfg().pve, clone_parallel=2))
    names = [f"s{i}" for i in range(8)]
    entries = provision.create(cd(names), cfg, pve, FakeGuac(), parallel=8, **QUIET)
    assert all(e.error == "" for e in entries)
    assert pve.max_placing == 2


def test_linked_clones_are_not_throttled():
    pve = FakePve(place_delay=0.02)
    names = [f"s{i}" for i in range(6)]
    provision.create(cd(names), CFG, pve, FakeGuac(), parallel=6, **QUIET)
    assert pve.max_placing > 2


def test_a_migration_that_outlasts_its_wait_is_finished_by_the_rerun():
    pve, guac = FakePve(task_timeout_for={"migrate-3100"}), FakeGuac()
    (first,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert first.error.startswith("migrate: still running to pve-node7")
    assert first.vmid == 3100 and first.node == "pve-node7"
    assert not any(c[0] == "config" for c in pve.calls)  # not set up on the wrong node
    # the rerun while PVE still holds the lock leaves it alone
    (again,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert again.error.startswith("migrate: still running") and "migrate lock" in again.error
    assert sum(1 for c in pve.calls if c[0] == "migrate") == 1
    # the move finished meanwhile: the rerun sets the VM up where it is and connects it
    pve.vms[3100].update(node="pve-node7", lock=None)
    (done,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert done.error == "" and done.node == "pve-node7" and done.vm_password
    assert sum(1 for c in pve.calls if c[0] == "migrate") == 1
    assert any(c[0] == "config" and c[1] == 3100 for c in pve.calls)
    assert pve.vms[3100]["status"] == "running" and "alice" in guac.users


def test_a_failed_migration_is_redone_by_the_rerun_then_set_up():
    """The bug this replaces: a seat with a VMID and a clone error went straight to connect."""
    pve, guac = FakePve(task_fail_for={"migrate-3100"}), FakeGuac()
    (first,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert first.error.startswith("migrate: ") and first.node == "pve-node6"
    pve.task_fail_for.clear()
    (again,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert again.error == "" and again.node == "pve-node7"
    assert [c[1:] for c in pve.calls if c[0] == "migrate"] == [
        ("pve-node6", 3100, "pve-node7"),
        ("pve-node6", 3100, "pve-node7"),
    ]
    assert pve.vms[3100]["status"] == "running" and "alice" in guac.users


def test_an_old_roster_clone_error_with_a_vmid_is_set_up_not_just_connected(tmp_path):
    """Rosters from before this change say "clone: ..." for a failed migration."""
    pve, guac = FakePve(task_fail_for={"migrate-3100"}), FakeGuac()
    (first,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    path = roster.path("k8s-101")
    roster.write(path, [replace(first, error="clone: PVE 500: migration aborted")])
    pve.task_fail_for.clear()
    (again,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert again.error == "" and again.node == "pve-node7"
    assert any(c[0] == "config" and c[1] == 3100 for c in pve.calls)


def test_a_clone_that_outlasts_its_wait_is_placed_by_the_rerun():
    pve, guac = FakePve(task_timeout_for={"clone-3100"}), FakeGuac()
    (first,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert first.error.startswith("clone: still running") and first.vmid == 3100
    pve.task_timeout_for.clear()
    (again,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert again.error == "" and again.node == "pve-node7"
    assert sum(1 for c in pve.calls if c[0] == "clone") == 1


def test_a_vm_that_is_gone_is_cloned_again():
    pve, guac = FakePve(task_fail_for={"migrate-3100"}), FakeGuac()
    (first,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert first.error.startswith("migrate: ")
    del pve.vms[3100]
    pve.task_fail_for.clear()
    (again,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert again.error == "" and sum(1 for c in pve.calls if c[0] == "clone") == 2


def test_a_rerun_leaves_a_clone_the_token_cannot_see_yet():
    """A full clone joins the pool only when it ends: invisible is not gone while PVE still
    holds the VMID, and cloning again would copy the template twice."""
    pve, guac = FakePve(task_timeout_for={"clone-3100"}), FakeGuac()
    provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    pve.hidden.add(3100)
    (again,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert again.error.startswith("clone: still running") and again.vmid == 3100
    assert sum(1 for c in pve.calls if c[0] == "clone") == 1


def test_a_vmid_now_used_by_another_seat_is_not_taken_over():
    pve, guac = FakePve(task_fail_for={"migrate-3100"}), FakeGuac()
    provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    # alice's VM went away and PVE handed 3100 to someone else's VM in the pool
    pve.vms[3100].update(name="lab-k8s-101-bob")
    pve.task_fail_for.clear()
    (again,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert again.error == "" and again.vmid != 3100
    assert pve.vms[3100]["name"] == "lab-k8s-101-bob"
    assert not any(c[0] == "config" and c[1] == 3100 for c in pve.calls)


def test_roster_vmids_are_not_handed_to_other_seats():
    pve, guac = FakePve(task_timeout_for={"clone-3100"}), FakeGuac()
    provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    del pve.vms[3100]  # PVE freed the id (in a real cluster the clone task may still own it)
    pve.task_timeout_for.clear()
    entries = provision.create(cd(["bob", "alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert {e.student: e.vmid for e in entries}["bob"] != 3100


def test_an_error_while_resuming_keeps_the_seat_resumable():
    pve, guac = FakePve(task_fail_for={"migrate-3100"}), FakeGuac()
    provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    real = pve.vm_config

    def vm_config(node, vmid):
        if vmid == 3100:
            raise PveError(596, "Broken pipe")
        return real(node, vmid)

    pve.vm_config = vm_config
    (again,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert again.error.startswith("migrate: ") and "Broken pipe" in again.error
    pve.vm_config, pve.task_fail_for = real, set()
    (done,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert done.error == "" and pve.vms[3100]["node"] == "pve-node7"


def test_a_lock_names_itself_and_how_to_clear_a_stale_one():
    pve, guac = FakePve(task_fail_for={"migrate-3100"}), FakeGuac()
    provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    pve.vms[3100]["lock"] = "backup"
    (again,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert "backup lock on VM 3100" in again.error and "qm unlock 3100" in again.error


def test_a_vm_already_moved_off_the_template_node_stays_where_it_is():
    """The target is picked again on every run; a finished move is not redone."""
    pve, guac = (
        FakePve(nodes=("pve-node5", "pve-node7"), task_timeout_for={"migrate-3100"}),
        FakeGuac(),
    )
    (first,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    other = "pve-node5" if first.node == "pve-node7" else "pve-node7"
    pve.vms[3100].update(node=other, lock=None)  # e.g. auto picked differently last time
    (done,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert done.error == "" and done.node == other
    assert sum(1 for c in pve.calls if c[0] == "migrate") == 1


def test_an_unexpected_error_before_setup_resumes_placement_not_connect():
    """A seat with a VMID and no VM password was never set up, whatever its error says."""
    pve, guac = FakePve(task_fail_for={"migrate-3100"}), FakeGuac()
    (first,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    roster.write(roster.path("k8s-101"), [replace(first, error="unexpected KeyError: 'node'")])
    pve.task_fail_for.clear()
    (again,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert again.error == "" and again.node == "pve-node7"
    assert any(c[0] == "config" and c[1] == 3100 for c in pve.calls)


def test_a_clone_that_never_shows_up_says_how_to_get_unstuck():
    pve, guac = FakePve(task_timeout_for={"clone-3100"}), FakeGuac()
    provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    pve.hidden.add(3100)
    (again,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert (
        "qm config 3100 names lab-k8s-101-alice" in again.error and "qm destroy 3100" in again.error
    )


def test_a_clone_whose_reply_was_lost_keeps_its_vmid_and_is_not_cloned_twice():
    pve, guac = FakePve(), FakeGuac()
    real = pve.clone

    def clone(*a, **kw):
        real(*a, **kw)  # PVE did it; the answer never arrived
        raise PveError(596, "Broken pipe")

    pve.clone = clone
    (first,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert first.error.startswith("clone: ") and first.vmid == 3100
    pve.clone = real
    (again,) = provision.create(cd(["alice"]), local_cfg(), pve, guac, parallel=1, **QUIET)
    assert again.error == "" and again.vmid == 3100 and again.node == "pve-node7"
    assert sorted(pve.vms) == [3100]


def test_k8s_rerun_with_another_init_cluster_deletes_first():
    pve = FakePve(k8s_exit_for={"lab-k8s-101-alice": 1})
    guac = FakeGuac()
    provision.create(k8s_cd(["alice"], "ha"), CFG, pve, guac, parallel=1, **QUIET)
    pve.k8s_exit_for.clear()
    (again,) = provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert again.error == ""
    assert "'tkctl delete cluster tk8s --yes; tkctl create cluster tk8s && " in script_of(
        execs(pve)[-1]
    )
    assert "k8s-default" in pve.vms[3100]["tags"].split(";")


def test_k8s_rerun_of_a_vm_without_a_k8s_tag_deletes_first():
    pve = FakePve(k8s_exit_for={"lab-k8s-101-alice": 1})
    guac = FakeGuac()
    provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    pve.vms[3100]["tags"] = "lab;class-k8s-101"  # what was built is unknown
    pve.k8s_exit_for.clear()
    provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert "'tkctl delete cluster tk8s --yes; " in script_of(execs(pve)[-1])


def test_k8s_rerun_with_the_same_file_resumes(tmp_path):
    f = tmp_path / "demo.yaml"
    f.write_text("metadata:\n  name: demo\n")
    pve = FakePve(k8s_exit_for={"lab-k8s-101-alice": 1})
    guac = FakeGuac()
    provision.create(k8s_cd(["alice"], str(f)), CFG, pve, guac, parallel=1, **QUIET)
    pve.k8s_exit_for.clear()
    (again,) = provision.create(k8s_cd(["alice"], str(f)), CFG, pve, guac, parallel=1, **QUIET)
    assert again.error == ""
    script = script_of(execs(pve)[-1])
    assert "|| tkctl create cluster -f /var/lib/tklab/cluster.yaml; } && " in script
    assert "delete" not in script


def test_describe_reads_a_file_tag_with_its_digest_and_the_old_bare_one():
    for tag in ("k8s-file", "k8s-file-0123456789ab"):
        assert provision.init_cluster_of({"tags": f"lab;{tag}"}) == "cluster.yaml"


def test_a_busy_rerun_with_a_new_value_keeps_the_old_tag_so_the_next_one_deletes():
    """The tag says what was built; it may only change once the new command got the lock."""
    pve = FakePve(k8s_exit_for={"lab-k8s-101-alice": 1})
    guac = FakeGuac()
    provision.create(k8s_cd(["alice"], "ha"), CFG, pve, guac, parallel=1, **QUIET)
    pve.k8s_exit_for["lab-k8s-101-alice"] = provision.K8S_BUSY
    (busy,) = provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert "still running" in busy.error
    assert "k8s-ha" in pve.vms[3100]["tags"].split(";")
    pve.k8s_exit_for.clear()
    (again,) = provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert again.error == ""
    assert "'tkctl delete cluster tk8s --yes; " in script_of(execs(pve)[-1])
    assert "k8s-default" in pve.vms[3100]["tags"].split(";")


def test_a_rerun_whose_exec_fails_keeps_the_old_tag():
    pve = FakePve(k8s_exit_for={"lab-k8s-101-alice": 1})
    guac = FakeGuac()
    provision.create(k8s_cd(["alice"], "ha"), CFG, pve, guac, parallel=1, **QUIET)
    real = pve.agent_exec
    pve.agent_exec = lambda node, vmid, command: (_ for _ in ()).throw(PveError(500, "agent"))
    (e,) = provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert e.error == "k8s: PVE 500: agent" and "k8s-ha" in pve.vms[3100]["tags"].split(";")
    pve.agent_exec, pve.k8s_exit_for = real, {}
    provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, **QUIET)
    assert "'tkctl delete cluster tk8s --yes; " in script_of(execs(pve)[-1])


def test_the_tag_records_the_file_content_that_was_sent(tmp_path, monkeypatch):
    f = tmp_path / "demo.yaml"
    f.write_text("metadata:\n  name: demo\n")
    pve, guac = FakePve(), FakeGuac()
    real = provision._setup

    def setup_then_edit(c, s, e):  # the instructor saves the file while the VM boots
        out = real(c, s, e)
        f.write_text("metadata:\n  name: demo\nspec: {}\n")
        return out

    monkeypatch.setattr(provision, "_setup", setup_then_edit)
    provision.create(k8s_cd(["alice"], str(f)), CFG, pve, guac, parallel=1, **QUIET)
    sent = next(c for c in pve.calls if c[0] == "file-write")[3]
    assert f"k8s-file-{provision.file_digest(sent)}" in pve.vms[3100]["tags"].split(";")


def test_a_resumed_build_skips_create_when_the_cluster_finished_meanwhile():
    """A build that outlived K8S_TIMEOUT may be Ready by the rerun; tkctl create refuses a
    Ready cluster, so the rerun goes straight to use and verify."""
    resumed = provision.k8s_command("default", "tk8s", rerun=True)[2]
    ready = 'grep -A1 -x status: /opt/taroko/clusters/tk8s/cluster.yaml | grep -qx "  phase: Ready"'
    assert f"'{{ {ready} || tkctl create cluster tk8s; }} && tkctl use cluster tk8s && " in resumed
    for script in (
        provision.k8s_command("default", "tk8s", rerun=False)[2],
        provision.k8s_command("default", "tk8s", rerun=True, fresh=True)[2],
    ):
        assert "phase: Ready" not in script


def test_a_tag_that_cannot_be_written_after_the_build_does_not_fail_the_seat():
    pve = FakePve(k8s_exit_for={"lab-k8s-101-alice": 1})
    guac = FakeGuac()
    provision.create(k8s_cd(["alice"], "ha"), CFG, pve, guac, parallel=1, **QUIET)
    pve.k8s_exit_for.clear()
    real = pve.set_config

    def set_config(node, vmid, **kv):
        if "tags" in kv:
            raise PveError(500, "cfs lock")
        return real(node, vmid, **kv)

    pve.set_config = set_config
    said: list[str] = []
    (e,) = provision.create(k8s_cd(["alice"]), CFG, pve, guac, parallel=1, log=said.append)
    assert e.error == ""
    assert any("cfs lock" in m and "tag" in m for m in said)


def test_wait_scale_reaches_tkctl_and_stretches_tklabs_own_wait():
    plain = provision.k8s_command("default", "tk8s", rerun=False)[2]
    assert "TK_WAIT_SCALE" not in plain
    scaled = provision.k8s_command("default", "tk8s", rerun=False, wait_scale=2.5)[2]
    assert "bash -lc 'export TK_WAIT_SCALE=2.5; tkctl create cluster tk8s && " in scaled
    assert provision.k8s_command("ha", "x", rerun=False, wait_scale=3)[2].count("SCALE=3;") == 1
    assert provision.k8s_timeout(None) == provision.K8S_TIMEOUT
    assert provision.k8s_timeout(3) == 3 * provision.K8S_TIMEOUT
    assert provision.k8s_timeout(0.5) == provision.K8S_TIMEOUT  # never shorter than tklab's own


def test_a_class_with_wait_scale_builds_with_it(monkeypatch):
    monkeypatch.setattr(provision.time, "sleep", lambda s: None)
    c = k8s_cd(["alice"])
    pve, guac = FakePve(k8s_hold=threading.Event()), FakeGuac()  # never exits
    (e,) = provision.create(replace(c, wait_scale=2), CFG, pve, guac, parallel=1, **QUIET)
    assert "export TK_WAIT_SCALE=2;" in script_of(execs(pve)[0])
    assert e.error.startswith(f"k8s: still running after {2 * provision.K8S_TIMEOUT}s")
