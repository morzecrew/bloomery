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
orchestrates nothing, reads no warehouse and calls no LLM — SQLMesh, dbt and Cube run what
it emits — and the same specs compiled by the same release give byte-identical output.

Your specs declare what SQL cannot: **grains, units, tax bases and additivity**. bloomery
refuses to compile a model that does not preserve them, and to plan a query it cannot
derive from them. This model would run fine and return the wrong number:

```text
GuardrailError:
  1 error(s):
  - marts: marts.order_items.measures.shipping: measure 'shipping' has grain 'order'
    (one row per order), not the mart's grain 'order_item' (one row per line on an
    order) [...]
    Flattened into the mart it is duplicated once per 'order_item' row and any SUM over
    it overstates. Fix: remove it from this mart's measures, or serve it from a mart at
    grain 'order'
```

It checks what you declared, not whether your declarations are true of your data:
[what bloomery proves](https://morzecrew.github.io/bloomery/latest/concepts/what-bloomery-proves/)
draws that line.

## Install

```bash
uv add bloomery                     # or: pip install bloomery
npx skills add morzecrew/bloomery   # optional: the skill for an agent writing your specs
```

Python 3.12 to 3.14. No orchestrator, cloud SDK or database driver. bloomery is 0.x: a
minor release may break the Python API, always with a changelog entry, so pin the minor
(`bloomery~=0.MINOR.0`).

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

The same specs plan metric requests into SQL; the
[quickstart](https://morzecrew.github.io/bloomery/latest/get-started/quickstart/) walks
through both, and [`examples/quickstart/`](examples/quickstart/) runs them.

## Learn more

- [Documentation](https://morzecrew.github.io/bloomery/latest/)
- [Examples](examples/): the quickstart, specs it refuses, SQLMesh, dbt and Cube running,
  a lakehouse, a retrieval manifest
- [Stability](https://morzecrew.github.io/bloomery/latest/reference/stability/) and the [changelog](CHANGELOG.md)

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities privately, as
[SECURITY.md](SECURITY.md) describes. MIT licence.

sensencajo PR test
