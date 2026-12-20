"""Configuration validation and hot cutover display must not start the updater."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge.updater import UpdateManager


class UpdatePresentation(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/"VERSION").write_text("0.4.41",encoding="utf8")

    def test_legacy_daily_and_selected_interval(self):
        config=self.root/"data"/"updater_config.json"
        config.parent.mkdir()
        config.write_text(json.dumps({"checkIntervalMin":1440,"scheduleTime":"22:00"}),encoding="utf8")
        m=UpdateManager(self.root)
        self.assertEqual(m._config["scheduleMode"],"daily")
        now=int(time.time()*1000)
        m._state["lastCheckMs"]=now
        with patch.object(m,"_resolve_token",return_value=("","none")):
            m.update_config(dict(autoUpdate=True,checkIntervalMin=2880,scheduleMode="interval"))
        self.assertEqual(m._state["nextCheckMs"],now+2880*60000)
        self.assertEqual(UpdateManager(self.root)._config["scheduleMode"],"interval")
        for invalid in (dict(scheduleMode="weekly"), dict(checkIntervalMin=4), dict(checkIntervalMin=10081),
                        dict(idleGraceS=2),dict(idleGraceS=301),dict(scheduleTime="24:60")):
            with self.assertRaises(ValueError):
                m.update_config(invalid)

    def test_staged_files_are_not_running_version(self):
        manager=UpdateManager(self.root)
        (self.root/"VERSION").write_text("0.4.42",encoding="utf8")
        with patch.object(manager,"_resolve_token",return_value=("","none")):
            status=manager.get_status()
        self.assertEqual(status["runningVersion"],"0.4.41")
        self.assertEqual(status["currentVersion"],"0.4.42")
        self.assertEqual(UpdateManager(self.root).running_version,"0.4.42")
