<p align="center">
  <a href="https://morzecrew.github.io/bloomery/">
    <img src="https://raw.githubusercontent.com/morzecrew/bloomery/main/.github/assets/bloomery-banner.png" alt="bloomery">
  </a>
</p>

<div align="center">

[![PyPI](https://img.shields.io/pypi/v/bloomery?logo=pypi&logoColor=white)](https://pypi.org/project/bloomery/)
[![Python](https://img.shields.io/pypi/pyversions/bloomery?logo=python&logoColor=white)](https://pypi.org/project/bloomery/)
[![Coverage](https://codecov.io/gh/morzecrew/bloomery/branch/main/graph/badge.svg)](https://codecov.io/gh/morzecrew/bloomery)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/morzecrew/bloomery/badge)](https://scorecard.dev/viewer/?uri=github.com/morzecrew/bloomery)
[![Licence](https://img.shields.io/pypi/l/bloomery)](LICENSE)

</div>

**bloomery** compiles declarative data specs into SQLMesh, dbt and Cube artifacts, a
MetricFlow manifest, and SQL for metric requests. It is a pure function: it runs nothing,
reads no warehouse, and returns byte-identical output for the same specs.

Your specs declare what SQL cannot: **grains, units, tax bases and additivity**. So
bloomery refuses the model that runs fine and returns the wrong number:

```text
GuardrailError:
  - marts.order_items.measures.shipping: measure 'shipping' has grain 'order' (one row
    per order), not the mart's grain 'order_item' (one row per line on an order) [...]
    Flattened into the mart it is duplicated once per 'order_item' row and any SUM over
    it overstates. Fix: remove it from this mart's measures, or serve it from a mart at
    grain 'order'
```

## Install

```bash
uv add bloomery                     # or: pip install bloomery
npx skills add morzecrew/bloomery   # optional: the skill for an agent writing your specs
```

Python 3.12 to 3.14. No orchestrator, cloud SDK or database driver.

## Use

```python
from bloomery import Target, compile_project, load_catalog, load_project

catalog = load_catalog(catalog_yaml)    # YAML strings in, never paths
project = load_project(spec_files)      # {file name: YAML string}

for artifact in compile_project(project, target=Target.SQLMESH, dialect="duckdb", catalog=catalog):
    print(artifact.path)                # writing the files is yours
```

Or from the shell:

```bash
bloomery compile specs/ --target sqlmesh --dialect duckdb --out out/
bloomery resolve specs/                 # what is computable, missing or refused
```

The same specs plan metric requests into SQL. The
[quickstart](examples/quickstart/) shows both, and the test suite runs it on every commit.

## Learn more

- [Documentation](https://morzecrew.github.io/bloomery/latest/)
- [What bloomery proves](https://morzecrew.github.io/bloomery/latest/concepts/what-bloomery-proves/), and what it cannot
- [Examples](examples/): the quickstart, specs it refuses, every target running, a lakehouse
- [Stability](https://morzecrew.github.io/bloomery/latest/reference/stability/) and the [changelog](CHANGELOG.md)

bloomery does not execute SQL, orchestrate, read your warehouse or call an LLM: SQLMesh,
dbt and Cube run what it emits.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities privately, as
[SECURITY.md](SECURITY.md) describes. MIT licence.
