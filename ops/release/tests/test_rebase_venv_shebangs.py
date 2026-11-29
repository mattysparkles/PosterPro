import importlib.util
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).parents[1] / "rebase_venv_shebangs.py"
SPEC = importlib.util.spec_from_file_location("rebase_venv_shebangs", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class RebaseVenvShebangsTests(unittest.TestCase):
    def test_rebases_only_console_script_shebangs_and_skips_symlinks(self):
        with tempfile.TemporaryDirectory(prefix="posterpro-venv-rebase-") as temp:
            root = Path(temp)
            source = root / "candidate" / "backend-venv"
            target = root / "release" / "backend-venv"
            (source / "bin").mkdir(parents=True)
            (target / "bin").mkdir(parents=True)
            script = target / "bin" / "celery"
            script.write_bytes(
                f"#!{source}/bin/python\nprint('{source}')\n".encode()
            )
            legacy = target / "bin" / "uvicorn"
            legacy.write_text(
                "#!/opt/apps/posterpro/releases/older-candidate/backend-venv/bin/python\n"
            )
            other = target / "bin" / "plain-data"
            other.write_text(f"{source}/bin/python\n")
            linked = target / "bin" / "python"
            linked.symlink_to("/usr/bin/python3")

            changed = MODULE.rebase(source, target)

            content = script.read_text()
            self.assertEqual(changed, 2)
            self.assertTrue(content.splitlines()[0].startswith(f"#!{target}/bin/python"))
            self.assertIn(f"print('{source}')", content)
            self.assertEqual(legacy.read_text(), f"#!{target}/bin/python\n")
            self.assertEqual(other.read_text(), f"{source}/bin/python\n")
            self.assertTrue(linked.is_symlink())


if __name__ == "__main__":
    unittest.main()
