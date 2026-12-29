import re
import tomllib
import unittest
from pathlib import Path

import maske
from maske import server


ROOT = Path(__file__).resolve().parents[1]


class PackagingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (ROOT / "pyproject.toml").open("rb") as f:
            cls.project = tomllib.load(f)

    def test_project_metadata_and_dynamic_version(self):
        project = self.project["project"]
        self.assertEqual(project["name"], "maske")
        self.assertEqual(project["requires-python"], ">=3.11")
        self.assertIn("version", project["dynamic"])
        self.assertEqual(self.project["tool"]["setuptools"]["dynamic"]["version"]["attr"],
                         "maske.__version__")
        self.assertTrue(maske.__version__)
        self.assertEqual(project["license"], "Apache-2.0")
        self.assertEqual(project["license-files"], ["LICENSE"])
        self.assertIn("Programming Language :: Python :: 3.11", project["classifiers"])
        self.assertIn("Programming Language :: Python :: 3.12", project["classifiers"])
        self.assertIn("Programming Language :: Python :: 3.13", project["classifiers"])
        self.assertNotIn("dependencies", project)

    def test_console_script_and_optional_postgres_dependency(self):
        project = self.project["project"]
        self.assertEqual(project["scripts"]["maske"], "maske.__main__:main")
        self.assertEqual(project["optional-dependencies"]["postgres"], ["pg8000>=1.31,<2"])

    def test_widget_is_in_package_and_server_serves_it(self):
        expected = ROOT / "maske" / "widget" / "index.html"
        self.assertIn("widget/index.html", self.project["tool"]["setuptools"]["package-data"]["maske"])
        self.assertTrue(expected.is_file())
        self.assertEqual(Path(server.WIDGET_DIR) / "index.html", expected)

    def test_compose_and_helm_chart_are_present(self):
        self.assertTrue((ROOT / "deploy" / "compose" / "compose.yaml").is_file())
        self.assertTrue((ROOT / "deploy" / "helm" / "maske" / "Chart.yaml").is_file())

    def test_helm_chart_uses_the_published_image_of_this_version(self):
        chart = (ROOT / "deploy" / "helm" / "maske" / "Chart.yaml").read_text(encoding="utf-8")
        values = (ROOT / "deploy" / "helm" / "maske" / "values.yaml").read_text(encoding="utf-8")
        workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertEqual(re.search(r'(?m)^appVersion: "(.+)"$', chart).group(1), maske.__version__)
        self.assertEqual(re.search(r'(?m)^  tag: "(.+)"$', values).group(1), maske.__version__)
        self.assertEqual(re.search(r"(?m)^  repository: (.+)$", values).group(1),
                         re.search(r"(?m)^      IMAGE: (.+)$", workflow).group(1))
