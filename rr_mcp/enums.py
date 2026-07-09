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
        # destructive — require confirm=True
        "delete": L.lDelete,
        "abort": L.lAbort,
        "reset_delete_frames": L.lResetNDeleteFrames,
    }


DESTRUCTIVE_JOB = {"delete", "abort", "reset_delete_frames"}


def client_command_map(rrLib):
    C = rrLib._ClientCommand
    return {
        "enable": C.cEnable,
        "disable": C.cDisable,
        "reload_config": C.cReloadAllConfig,
        "wake": C.cWOL,
        # destructive — require confirm=True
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
