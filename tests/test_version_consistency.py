from pathlib import Path
import tomllib
import unittest

from ems_gpt_hp import __version__


class VersionConsistencyTests(unittest.TestCase):
    def test_runtime_package_and_home_assistant_manifest_versions_match(self):
        root = Path(__file__).resolve().parents[1]
        package_version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
        config = (root / "ems_gpt_hp" / "config.yaml").read_text()
        manifest_version = next(
            line.split(":", 1)[1].strip().strip('"')
            for line in config.splitlines()
            if line.startswith("version:")
        )
        self.assertEqual(__version__, package_version)
        self.assertEqual(__version__, manifest_version)


if __name__ == "__main__":
    unittest.main()
