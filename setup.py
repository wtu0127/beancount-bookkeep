"""Compatibility shim so older pip versions (< 21.3, e.g. Anaconda Python 3.8) support `pip install -e .`."""

from setuptools import find_packages, setup

setup(
    name="beancount-bookkeep",
    version="0.1.0",
    description="100% local CLI & CSV importers for monthly Beancount bookkeeping.",
    python_requires=">=3.8",
    package_dir={"": "src"},
    packages=find_packages(where="src"),
    install_requires=[
        "beancount>=2.3,<3.0",
        "python-dateutil>=2.8",
        "titlecase>=2.4",
    ],
    entry_points={
        "console_scripts": [
            "bookkeep=beancount_bookkeep.cli:main",
        ],
    },
)
