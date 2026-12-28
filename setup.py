"""Setup configuration for FrameLoad."""
import os
import re

from setuptools import find_packages, setup

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "frameload", "__init__.py"), encoding="utf-8") as f:
    VERSION = re.search(r'^__version__ = "(.+)"$', f.read(), re.M).group(1)

setup(
    name="frameload",
    version=VERSION,
    license="GPL-3.0-only",
    description="All-in-One On-Device VR Sideloading, Catalog Downloader, and Game Manager for Steam Frame",
    author="Crypto90",
    packages=find_packages(include=["frameload", "frameload.*"]),
    include_package_data=True,
    package_data={
        "frameload": [
            "catalog/*.json",
            "web/templates/*",
            "web/static/css/*",
            "web/static/css/skins/*",
            "web/static/i18n/*",
            "web/static/js/*",
            "web/static/js/skins/*",
            "web/static/fonts/*",
            "web/static/assets/*",
        ]
    },
    entry_points={
        "console_scripts": [
            "frameload=frameload.cli:main",
        ]
    },
    python_requires=">=3.11",
)
