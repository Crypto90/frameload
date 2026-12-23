"""The launch log's rules: every one of them must read a real line and give a finding that can be shown."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from frameload.manager import launchlog

# One line for each way a rule can match (title -> lines). A rule without a line here fails the test below.
SAMPLES = {
    "The APK has no launcher activity": ["ERROR: APP_ACTIVITY is empty, check APK metadata?"],
    "Lepton could not read the APK": ["ERROR: APP_PACKAGE_ID is empty"],
    "podman ran out of kernel keyrings": ["Error: crun: create keyring `abc`: Disk quota exceeded"],
    "Android refused to install the APK": ["App installation failed: INSTALL_FAILED_NO_MATCHING_ABIS"],
    "The game's files were not found": ["Game files missing at /run/media/deck/SD/quest-frame/com.a", "storage not mounted"],
    "Lepton was not found": ["Lepton runtime not found on this system."],
    "The game asks for OpenXR 1.1": ["E OpenXR : xrCreateInstance: XR_ERROR_API_VERSION_UNSUPPORTED"],
    "The game's data files are missing": [
        "E Unity : RuntimeData is null", "W Unity : Unable to find OBB", "E UE4 : OBB file not found",
        "unable to load from url : jar:file:///data/app/base.apk!/assets/aa/settings.json"],
    "The app needs an Android service that Lepton does not have": [
        "java.lang.NullPointerException: null cannot be cast to non-null type android.net.nsd.NsdManager"],
    "The game needs Meta's runtime": [
        'E Unity : dlopen failed: library "libOVRPlugin.so" not found',
        'E linker : dlopen failed: library "libvrapi.so" not found: needed by libgame.so',
        "java.lang.UnsatisfiedLinkError: No implementation found for void com.oculus.sdk.OVRManager.init()",
        "java.lang.UnsatisfiedLinkError: dlopen failed: library \"libvrapi.so\" not found"],
    "The game was already starting": ["com.a is already starting or running"],
    "The graphics processor hung": ["error: ZINK: vkQueueSubmit failed (VK_ERROR_DEVICE_LOST)", "zink: DEVICE LOST"],
    "The game crashed": ["E AndroidRuntime: FATAL EXCEPTION: main", "F libc : Fatal signal 11 (SIGSEGV), code 1",
                         "I Zygote : Process 1234 exited due to signal 6 (Aborted)"],
    "Closed by its launcher": ["Signal SIGTERM received, killing container..."],
    "The program stopped with an error": ["[FrameLoad] 2026-12-23 10:00:00 ended with exit status 3"],
    "The game was running": ["I FrameBridge: FrameBridge: pacing: 72.0 fps, displayTime vs predicted: avg 1.2 ms"],
    "The container stopped early": ["Early-exit"],
    "Lepton stopped copying the game's log": ["logcat: Unexpected EOF!", "Logcat read failure"],
}


class TestRules(unittest.TestCase):
    def test_every_rule_reads_its_line_and_gives_a_text(self):
        self.assertEqual(set(SAMPLES), {title for _, _, title, _ in launchlog.RULES})
        for _, severity, title, advice in launchlog.RULES:
            for line in SAMPLES[title]:
                with self.subTest(line=line):
                    findings = launchlog.diagnose(["Lepton 3.0.5 starting up", line])
                    shown = "The game was running (72 fps)" if severity == "ok" else title  # only this one has a number
                    self.assertIn({"severity": severity, "title": shown, "advice": advice}, findings)
                    json.dumps(findings)

    def test_a_broken_rule_costs_only_its_own_finding(self):
        broken = [(r"Early-exit(", "error", "Not a pattern", ""), (r"FrameBridge: pacing: (?P<fps>\w+)", "ok", "Not a number", "")]
        said = io.StringIO()
        with patch.object(launchlog, "RULES", broken + launchlog.RULES), redirect_stdout(said):
            findings = launchlog.diagnose(["Early-exit", "FrameBridge: pacing: many fps"])
        self.assertEqual([f["title"] for f in findings], ["The container stopped early"])
        self.assertIn("Not a pattern", said.getvalue())


if __name__ == "__main__":
    unittest.main()
