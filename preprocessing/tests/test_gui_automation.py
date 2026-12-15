import os
import sys
import threading
import tkinter as tk
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from tkinter import ttk
from types import SimpleNamespace

import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, RTStructureSetStorage

from artemis_preprocessing.gui import app
from artemis_preprocessing.io.quiet_period import QUIET_WINDOW_ENV


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


@pytest.fixture
def workflow(monkeypatch, tmp_path):
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk is unavailable: {exc}")
    root.withdraw()
    startup_sizes = []
    monkeypatch.setattr(root, "geometry", startup_sizes.append)
    startup_states = []
    monkeypatch.setattr(root, "state", startup_states.append)
    workers = []
    timers = {}
    base_plan_requests = []

    class QueuedThread:
        def __init__(self, target, daemon):
            self.target = target

        def start(self):
            workers.append(self.target)

    def after(delay, callback):
        token = object()
        timers[token] = (delay, callback)
        return token

    def run_timer(delay):
        token = next(token for token, (ms, _) in timers.items() if ms == delay)
        _, callback = timers.pop(token)
        callback()

    input_root = tmp_path / "input"
    base_root = tmp_path / "base"
    daily_dir = input_root / "DEMO"
    base_dir = base_root / "DEMO" / "Example"
    daily_dir.mkdir(parents=True)
    base_dir.mkdir(parents=True)
    daily_file = str(daily_dir / "example-mr.dcm")

    daily_series = {
        "1.2.4": {
            "modality": "MR", "description": "Example MR",
            "date": "", "time": "", "files": [daily_file],
        },
        "1.2.5": {
            "modality": "RTSTRUCT", "description": "Example structures",
            "date": "", "time": "", "files": [], "references": ["1.2.4"],
        },
    }

    def list_series(directory):
        if directory == str(base_dir):
            return {"1.2.3": {"modality": "CT"}}
        return daily_series.copy()

    monkeypatch.setattr(
        app,
        "threading",
        SimpleNamespace(
            Thread=QueuedThread,
            current_thread=threading.current_thread,
            main_thread=threading.main_thread,
        ),
    )
    monkeypatch.setattr(sys, "argv", ["artemis-preprocessing", "DEMO", "Example", "1.2.1"])
    monkeypatch.delenv(QUIET_WINDOW_ENV, raising=False)
    monkeypatch.setattr(app, "load_environment", lambda *_: None)
    monkeypatch.setattr(app, "configure_sitk_threads", lambda: None)
    paths = {"INPUT_DIR": str(input_root), "BASEPLAN_DIR": str(base_root)}
    monkeypatch.setattr(app, "require_env", paths.__getitem__)
    monkeypatch.setattr(app, "get_patient_name", lambda _: "Demo patient")
    monkeypatch.setattr(app, "get_base_plan", lambda *args: base_plan_requests.append(args))
    monkeypatch.setattr(app, "wait_for_stable_imaging", lambda *_: None)
    monkeypatch.setattr(app, "_has_old_dicom_files", lambda *_: False)
    monkeypatch.setattr(app, "rename_all_dicom_files", lambda *_: None)
    monkeypatch.setattr(app, "check_if_ct_present", lambda *_: False)
    monkeypatch.setattr(app, "resample_mr_series_by_description", lambda *_, **__: None)
    monkeypatch.setattr(app, "list_dicom_series", list_series)
    monkeypatch.setattr(root, "after", after)
    monkeypatch.setattr(root, "after_cancel", timers.pop)
    monkeypatch.setattr(root, "mainloop", lambda: None)
    monkeypatch.setattr(app.tk, "Tk", lambda: root)

    try:
        console = StringIO()
        with redirect_stdout(console), redirect_stderr(console):
            app.main()
        sections = {
            widget.cget("text"): widget
            for widget in descendants(root)
            if isinstance(widget, tk.LabelFrame)
        }
        settings = sections["Settings"].winfo_children()
        button, status = sections["Full automation"].winfo_children()
        yield SimpleNamespace(
            startup_sizes=startup_sizes,
            startup_states=startup_states,
            requested_size=(root.winfo_reqwidth(), root.winfo_reqheight()),
            sections=sections,
            settings=settings,
            button=button,
            status=status,
            workers=workers,
            timers=timers,
            run_timer=run_timer,
            base_plan_requests=base_plan_requests,
            daily_file=daily_file,
            daily_series=daily_series,
            sent_tree=next(item for item in descendants(root) if isinstance(item, ttk.Treeview)),
        )
    finally:
        root.destroy()


def test_startup_window_is_larger_than_requested_layout(workflow):
    width, height = workflow.requested_size
    assert workflow.startup_sizes == [f"{width + 48}x{height + 32}"]


def test_startup_window_is_maximized_on_windows(workflow):
    assert workflow.startup_states == (["zoomed"] if sys.platform == "win32" else [])


def test_registration_actions_have_separate_rows(workflow):
    captions = ("Register", "Structure copy", "Send to Aria")
    actions = {
        widget.cget("text"): widget
        for widget in descendants(workflow.sections["Manual workflow"])
        if isinstance(widget, (tk.Button, tk.Label)) and widget.cget("text") in captions
    }
    register = actions["Register"]
    for row, caption in enumerate(captions):
        action = actions[caption]
        assert action.master == register.master
        assert action.grid_info()["row"] == row
        assert action.grid_info()["column"] == 0
        assert len(register.master.grid_slaves(row=row, column=1)) == 1


def test_sent_history_uses_about_a_quarter_of_output_height_and_scrolls(workflow):
    tree = workflow.sent_tree
    sent_panel = tree.master
    right_panel = sent_panel.master
    console = right_panel.grid_slaves(row=2, column=0)[0]
    scrollbar = sent_panel.grid_slaves(row=1, column=1)[0]
    root = tree.winfo_toplevel()

    assert scrollbar.cget("orient") == "vertical"
    for index in range(30):
        tree.insert("", "end", values=(f"Demo series {index}", "MR", 1, ""))
    root.deiconify()
    root.update()

    sent_height = sent_panel.winfo_height()
    output_height = sent_height + console.winfo_height()
    assert sent_height / output_height == pytest.approx(0.25, abs=0.02)
    assert 0.0 == tree.yview()[0] < tree.yview()[1] < 1.0
    assert scrollbar.get() == tree.yview()

    scrollbar.tk.call(scrollbar.cget("command"), "moveto", 1.0)
    tree.update_idletasks()
    assert tree.yview()[0] > 0.0
    assert tree.yview()[1] == 1.0
    assert scrollbar.get() == tree.yview()


def test_workflow_sections_and_stop_during_base_plan_fetch(workflow):
    assert list(workflow.sections) == ["Settings", "Full automation", "Manual workflow"]
    assert [item.cget("text") for item in workflow.settings] == [
        "Automatic registration approval",
        "Propagate PTVs (WARP study)",
        "Skip registration (Accela, MUSIC)",
    ]
    manual_widgets = list(descendants(workflow.sections["Manual workflow"]))
    assert {item.cget("text") for item in manual_widgets if isinstance(item, tk.Button)} == {
        "Get base plan", "Get imaging", "Register", "Send to Aria", "Delete selected series"
    }
    assert any(isinstance(item, tk.OptionMenu) for item in manual_widgets)
    assert workflow.button.cget("text") == "START"

    workflow.button.invoke()

    assert workflow.button.cget("text") == "STOP"
    assert workflow.status.cget("text") == "Running"
    assert all(item.cget("state") == tk.DISABLED for item in workflow.settings)
    assert len(workflow.workers) == 1

    workflow.button.invoke()

    assert workflow.button.cget("text") == "START"
    assert workflow.button.cget("state") == tk.DISABLED
    assert workflow.status.cget("text") == "Finishing current step…"
    assert all(item.cget("state") == tk.NORMAL for item in workflow.settings)
    workflow.button.invoke()
    assert len(workflow.workers) == 1

    workflow.workers.pop(0)()

    assert workflow.base_plan_requests == [("DEMO", "Example", "1.2.1")]
    assert workflow.workers == []
    assert workflow.button.cget("state") == tk.NORMAL
    assert workflow.status.cget("text") == "Stopped"


def test_imaging_refresh_waits_for_default_quiet_window(workflow, monkeypatch):
    waits = []
    monkeypatch.setattr(app, "wait_for_stable_imaging", lambda *args: waits.append(args))
    get_imaging = next(
        widget for widget in descendants(workflow.sections["Manual workflow"])
        if isinstance(widget, tk.Button) and widget.cget("text") == "Get imaging"
    )

    get_imaging.invoke()
    workflow.workers.pop(0)()

    assert waits == [(str(app.Path(workflow.daily_file).parent), 15.0)]


def test_invalid_quiet_window_setting_stops_startup(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["artemis-preprocessing", "DEMO", "Example", "1.2.1"])
    monkeypatch.setattr(app, "load_environment", lambda *_: None)
    monkeypatch.setattr(app, "configure_sitk_threads", lambda: None)
    paths = {"INPUT_DIR": str(tmp_path), "BASEPLAN_DIR": str(tmp_path)}
    monkeypatch.setattr(app, "require_env", paths.__getitem__)
    monkeypatch.setenv(QUIET_WINDOW_ENV, "0")
    monkeypatch.setattr(app.tk, "Tk", lambda: pytest.fail("GUI started with invalid setting"))

    console = StringIO()
    with redirect_stdout(console), pytest.raises(SystemExit) as exc:
        app.main()

    assert exc.value.code == 1
    assert QUIET_WINDOW_ENV in console.getvalue()


def test_stop_during_imaging_does_not_start_registration(workflow):
    workflow.button.invoke()
    workflow.workers.pop(0)()
    assert len(workflow.workers) == 1

    workflow.button.invoke()
    assert workflow.button.cget("state") == tk.DISABLED
    workflow.workers.pop(0)()

    assert workflow.workers == []
    assert workflow.button.cget("state") == tk.NORMAL
    assert all(delay != 5000 for delay, _ in workflow.timers.values())


def test_base_plan_failure_stops_registration_automation(workflow, monkeypatch):
    def fail_fetch(*args):
        raise ConnectionError("Simulated base-plan transfer failure")

    monkeypatch.setattr(app, "get_base_plan", fail_fetch)

    workflow.button.invoke()
    workflow.workers.pop(0)()

    register = next(
        widget for widget in descendants(workflow.sections["Manual workflow"])
        if isinstance(widget, tk.Button) and widget.cget("text") == "Register"
    )
    assert register.cget("state") == tk.DISABLED
    assert workflow.status.cget("text") == "Stopped"
    assert workflow.workers == []


def test_accela_automation_skips_base_plan_download(workflow, monkeypatch):
    monkeypatch.setattr(
        app, "get_base_plan", lambda *_: pytest.fail("Accela automation downloaded the base plan")
    )
    workflow.settings[2].invoke()

    workflow.button.invoke()

    assert workflow.status.cget("text") == "Running"
    assert len(workflow.workers) == 1  # imaging refresh, not a base-plan fetch
    workflow.workers.pop(0)()
    assert workflow.base_plan_requests == []


def test_registration_rejection_stops_automation(workflow, monkeypatch):
    approvals = []

    def reject_registration(*_, auto_approve, confirm_fn, **__):
        approvals.append(auto_approve)
        assert confirm_fn(0.8, "Example quality") is False
        return None, 0.8, None, None, False

    monkeypatch.setattr(app, "perform_registration", reject_registration)
    monkeypatch.setattr(app.messagebox, "askyesno", lambda *_: False)
    workflow.settings[0].invoke()
    workflow.button.invoke()
    workflow.workers.pop(0)()  # base plan
    workflow.workers.pop(0)()  # imaging
    assert any(delay == 5000 for delay, _ in workflow.timers.values())

    workflow.workers.pop(0)()  # registration

    assert approvals == [True]
    assert workflow.button.cget("text") == "START"
    assert workflow.status.cget("text") == "Stopped"
    assert all(item.cget("state") == tk.NORMAL for item in workflow.settings)
    assert all(delay != 5000 for delay, _ in workflow.timers.values())


def test_stopped_registration_keeps_its_propagation_setting(workflow, monkeypatch):
    propagation = []
    copy_caption = next(
        widget for widget in descendants(workflow.sections["Manual workflow"])
        if isinstance(widget, tk.Label) and widget.cget("text") == "Structure copy"
    )
    copy_status = copy_caption.master.grid_slaves(row=copy_caption.grid_info()["row"], column=1)[0]
    assert copy_status.cget("text") == ""

    def copy_structures(*_, propagate_ptvs, **__):
        propagation.append(propagate_ptvs)
        return SimpleNamespace(to_dict=dict)

    monkeypatch.setattr(
        app, "perform_registration", lambda *_, **__: (object(), 0.8, "1.2.4", "1.2.3", False)
    )
    monkeypatch.setattr(app, "_copy_structures_and_crop", copy_structures)
    workflow.settings[1].invoke()
    workflow.button.invoke()
    workflow.workers.pop(0)()  # base plan
    workflow.workers.pop(0)()  # imaging

    workflow.button.invoke()
    workflow.settings[1].invoke()
    workflow.workers.pop(0)()  # registration
    assert copy_status.cget("text") == "\u23F3"
    workflow.workers.pop(0)()  # copy
    workflow.run_timer(100)

    assert copy_status.cget("text") == "\u2705"
    assert propagation == [True]
    assert workflow.status.cget("text") == "Stopped"
    assert all(delay != 5000 for delay, _ in workflow.timers.values())


def test_stop_during_send_waits_for_the_transfer_to_finish(workflow, monkeypatch):
    transfers = []
    workflow.daily_series["1.2.5"]["files"] = ["example-structures.dcm"]
    monkeypatch.setattr(app, "_is_placeholder_rtstruct", lambda _: False)

    def send_files(files, progress_callback):
        transfers.append(files)
        return True

    monkeypatch.setattr(
        app, "perform_registration", lambda *_, **__: (object(), 0.8, "1.2.4", "1.2.3", False)
    )
    monkeypatch.setattr(app, "_copy_structures_and_crop", lambda *_, **__: SimpleNamespace(to_dict=dict))
    monkeypatch.setattr(app, "send_files_to_aria", send_files)
    workflow.button.invoke()
    workflow.workers.pop(0)()  # base plan
    workflow.workers.pop(0)()  # imaging
    workflow.workers.pop(0)()  # registration
    workflow.workers.pop(0)()  # copy
    workflow.run_timer(100)
    workflow.workers.pop(0)()  # refresh after copying
    workflow.run_timer(5000)
    workflow.workers.pop(0)()  # refresh for automation polling
    assert len(workflow.workers) == 1  # transfer

    workflow.button.invoke()
    assert workflow.button.cget("state") == tk.DISABLED
    workflow.workers.pop(0)()
    workflow.run_timer(100)

    assert transfers == [[workflow.daily_file, "example-structures.dcm"]]
    assert set(workflow.sent_tree.get_children()) == {"1.2.4", "1.2.5"}
    assert workflow.status.cget("text") == "Stopped"
    assert workflow.button.cget("state") == tk.NORMAL
    assert all(delay != 5000 for delay, _ in workflow.timers.values())


def test_accela_sends_new_imaging_with_structure_sets_but_no_registration(
    workflow, monkeypatch
):
    events = []
    created_rtstructs = []

    def create_placeholder(directory, series_uid, files):
        rtstruct_uid = f"{series_uid}.99"
        path = os.path.join(directory, f"RS_{series_uid}.dcm")
        meta = FileMetaDataset()
        meta.MediaStorageSOPClassUID = RTStructureSetStorage
        meta.MediaStorageSOPInstanceUID = rtstruct_uid
        meta.TransferSyntaxUID = ExplicitVRLittleEndian
        dataset = FileDataset(path, {}, file_meta=meta, preamble=b"\0" * 128)
        dataset.SOPClassUID = RTStructureSetStorage
        dataset.SOPInstanceUID = rtstruct_uid
        dataset.SeriesInstanceUID = rtstruct_uid
        dataset.Modality = "RTSTRUCT"
        dataset.save_as(path)
        created_rtstructs.append((series_uid, list(files)))
        workflow.daily_series[rtstruct_uid] = {
            "modality": "RTSTRUCT", "description": "Placeholder", "date": "", "time": "",
            "files": [path], "references": [series_uid],
        }

    def send_files(files, progress_callback):
        events.append(list(files))
        return True

    def unexpected_registration(*args, **kwargs):
        pytest.fail("Accela automation attempted registration or contour propagation")

    monkeypatch.setattr(app, "perform_registration", unexpected_registration)
    monkeypatch.setattr(app, "_copy_structures_and_crop", unexpected_registration)
    monkeypatch.setattr(app, "send_files_to_aria", send_files)
    monkeypatch.setattr(app, "_is_placeholder_rtstruct", lambda _: False)
    monkeypatch.setattr(app, "create_empty_rtstruct", create_placeholder)
    monkeypatch.setattr(
        app, "resample_mr_series_by_description", lambda *_, **__: events.append("preprocessed")
    )
    workflow.daily_series["1.2.5"]["files"] = ["example-structures.dcm"]
    workflow.daily_series["1.2.6"] = {
        "modality": "REG", "description": "Existing registration", "date": "", "time": "",
        "files": ["example-registration.dcm"], "references": ["1.2.4"],
    }
    for setting in workflow.settings:
        setting.invoke()

    workflow.button.invoke()
    workflow.workers.pop(0)()  # imaging
    workflow.workers.pop(0)()  # transfer
    workflow.run_timer(100)
    assert events == ["preprocessed", [workflow.daily_file, "example-structures.dcm"]]
    assert workflow.base_plan_requests == []
    assert set(workflow.sent_tree.get_children()) == {"1.2.4", "1.2.5"}
    assert workflow.sent_tree.set("1.2.4", "files") == "2"

    workflow.workers.pop(0)()  # refresh after transfer
    workflow.run_timer(5000)
    workflow.workers.pop(0)()  # unchanged imaging
    assert not workflow.workers
    assert created_rtstructs == []

    workflow.daily_series["1.2.7"] = {
        **workflow.daily_series["1.2.4"], "files": ["example-new-mr.dcm"],
    }
    workflow.run_timer(5000)
    workflow.workers.pop(0)()  # newly available imaging without a structure set
    assert created_rtstructs == [("1.2.7", ["example-new-mr.dcm"])]
    placeholder_path = workflow.daily_series["1.2.7.99"]["files"][0]
    workflow.workers.pop(0)()  # second transfer
    workflow.run_timer(100)

    assert [event for event in events if isinstance(event, list)] == [
        [workflow.daily_file, "example-structures.dcm"],
        ["example-new-mr.dcm", placeholder_path],
    ]
    assert set(workflow.sent_tree.get_children()) == {"1.2.4", "1.2.5", "1.2.7", "1.2.7.99"}

    workflow.workers.pop(0)()  # refresh after transfer
    workflow.run_timer(5000)
    workflow.workers.pop(0)()  # unchanged imaging is not sent again
    assert not workflow.workers
    assert created_rtstructs == [("1.2.7", ["example-new-mr.dcm"])]
