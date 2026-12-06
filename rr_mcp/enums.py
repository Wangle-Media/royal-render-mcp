"""Friendly-name <-> Royal Render enum mappings for job/client commands and filters."""


def job_command_map(rrJob):
    L = rrJob._LogMessage
    return {
        "enable": L.lEnable,
        "disable": L.lDisable,
        "restart": L.lReset,
        "reset": L.lReset,
        "clear_errors": L.lClearErrormessages,
        "approve": L.lApproveMain,
        "disapprove": L.lDisApproveMain,
        # clear the error count AND re-enable (the usual pair after a fix)
        "clear_errors_enable": L.lClearErrormessagesEnable,
        # put back nodes removed from this job by a client abort_deassign.
        # Restores ALL of them, including ones removed by hand in rrControl.
        "reassign_deassigned": L.lReassignDeassigned,
        "ignore_wait_for": L.lIgnoreWaitFor,
        # destructive - require confirm=True
        "delete": L.lDelete,
        "abort": L.lAbort,
        "reset_delete_frames": L.lResetNDeleteFrames,
        # take a job OUT of contention: plain abort leaves it enabled and the
        # server re-dispatches it at once.
        "disable_abort": L.lDisableAbort,
    }


DESTRUCTIVE_JOB = {"delete", "abort", "reset_delete_frames", "disable_abort"}


def client_command_map(rrLib):
    C = rrLib._ClientCommand
    return {
        "enable": C.cEnable,
        "disable": C.cDisable,
        "reload_config": C.cReloadAllConfig,
        "wake": C.cWOL,
        # abort only this client's current render (rrControl "Abort"); the
        # chunk goes back to the queue, the job itself is untouched.
        "abort": C.cAbortrrControl,
        "abort_disable": C.cAbortDisable,
        # abort + remove this node from the job it is rendering (other jobs
        # keep using the node) - the fix for "node fails on this job only".
        "abort_deassign": C.cAbortNDeassign,
        "abort_after_frame": C.cAbortAfterFrame,
        # destructive - require confirm=True
        "restart_client": C.cRestartClientExe,
        "reboot": C.cRestartMachine,
        "shutdown": C.cShutdownMachine,
    }


DESTRUCTIVE_CLIENT = {"restart_client", "reboot", "shutdown"}


def filter_map(rrLib):
    F = rrLib._filterIDs
    return {
        "all": F.isAll,
        "rendering": F.isRendering,
        "finished": F.isFinished,
        "disabled": F.isDisabled,
        "idle": F.isIdle,
        "waiting": F.isWaitFor,
    }
