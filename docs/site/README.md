# SAPPHIRE Flow documentation website

From the repository root, start the local preview and open
[http://127.0.0.1:8765/](http://127.0.0.1:8765/).

```sh
uv run --no-project python -m http.server 8765 --bind 127.0.0.1 --directory docs/site
```

The landing page in `index.html` introduces the forecast demo and links to the
technical docs index in `reference.html`. Add guide links to that index and
keep each guide in its topic's HTML file. The shared layout lives in
`styles.css`. Update the German and French landing pages and indexes when
their English counterparts change. Their index links lead to the English
guides. The landing page water animation lives in `water-motion.js`.
Its header control sits between the technical docs link and language selector.
The preview serves this directory over
loopback, with no build step or API connection. Keep reader-facing documentation
in the site and mark unfinished guides **Coming soon**. Use the repository
sources below when updating summaries.

Link to material reviewed for use on the public site. Check that public
tutorials, papers and standards lead to the intended source without a
project login. For a repository guide, configuration file or schema
awaiting review, show its name as plain text with a **Coming soon** label.

Resize the window to check the landing page, index, and guides at desktop and
mobile widths. Follow the demo and technical docs links from the landing page.
Check that each guide offers a route back to the index. Preserve existing
topic URLs and anchors in `reference.html`. List standards alignment only
where there is evidence of full alignment
with the named standard.

## Science documentation

The [science landing page](science-models.html) describes the forecast target,
methods, limitations and model development status. The detail pages cover [inputs and catchments](forecast-inputs.html),
[models and uncertainty](forecast-models.html), [forecast evaluation](forecast-evaluation.html),
and [scientific references](science-references.html). Preserve the science
landing page anchors when moving content. Describe methods and examples in
terms that apply across deployments. Date the
[model development status](science-models.html#development-status) to the inventory
or evidence it describes. Record changes to the test configuration in the
model card and identify the benchmark and evaluation setup with any released
results. Label synthetic examples.

For restricted gauge data, prepare public benchmark figures from approved
aggregates. Review counts, labels and file metadata for identifying detail.
Keep station-level inputs and provenance with the evaluation evidence.

## Repository sources

- Science and models. [Forecast model interface analysis](../requirements/03-forecast-interface-adherence.md) ·
  [Illustrative AquaCast CMAL configuration](../../config/examples/aquacast-cmal.example.yaml) ·
  [Basin package contract](../requirements/04-basin-static-artifact-contract.md)
- Forecast evaluation. [CRPS implementation](../../src/sapphire_flow/services/skill/metrics.py) ·
  [Quantile skill and threshold verification](../operations/quantile-skill-recomputation.md)
- Technical reference. [System architecture](../architecture-context.md) ·
  [Configuration reference](../spec/config-reference.toml) ·
  [Developer quickstart](../../README.md#developer-quick-start)

## Publish with GitHub Pages

The [public documentation](https://hydrosolutions.github.io/SAPPHIRE_flow/)
is published by the [Documentation Pages workflow](../../.github/workflows/docs-pages.yml).
Pull requests check the public files and their local links. Updates to this
site or its workflow on `main` deploy to GitHub Pages. When adding a public
page or asset, include it in the file list in
[`tools/prepare_docs_pages.py`](../../tools/prepare_docs_pages.py).

For the first release, record the content review and owner approval on the
implementation PR. A repository administrator selects **GitHub Actions** under
**Settings → Pages** and limits the `github-pages` environment to deployments
from `main`. The owner's merge triggers the first deployment. A failed run can
be retried with **Run workflow** from the current `main`. Confirm the URL
reported by the deployment and check it while signed out.
[GitHub Pages publishing guide](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site#publishing-with-a-custom-github-actions-workflow)

## Public API documentation

Use the [maintained API guide](https://github.com/hydrosolutions/SAPPHIRE_flow/blob/main/docs/api/README.md)
and its synthetic examples as the source for the tutorial. Keep exercises
offline using static responses. Use reserved example hostnames for any full
illustrative URLs. Review public files for real server addresses, credentials,
internal routes, and restricted data. A link to a partner's workshop needs
a content and sharing review before it can be included in the public site.

Pages serves the documentation independently of the forecast API. Readers who
need live API access can obtain the address and credentials through their
deployment's access process. Live access continues through the API's existing
authentication and authorization controls.
