# SAPPHIRE Flow documentation website

From the repository root, start the local preview and open
[http://127.0.0.1:8765/](http://127.0.0.1:8765/).

```sh
uv run --no-project python -m http.server 8765 --bind 127.0.0.1 --directory docs/site
```

Edit the homepage tiles in `index.html`, the content in each topic's HTML file,
and the shared layout in `styles.css`. The preview serves this directory over
loopback, with no build step or API connection. Keep reader-facing documentation
in the site and mark unfinished guides **Coming soon**. Use the repository
sources below when updating summaries.

Resize the window to check the tiles and topic pages at desktop and mobile
widths. Open each tile and use **Documentation home** to return. The
`reference.html` index also preserves the links shared before the topics were
split. List standards alignment only where there is evidence of full alignment
with the named standard.

## Repository sources

- Science and models. [Nepal modelling notes](../design/v1-nepal-modelling.md) ·
  [Forecast model interface analysis](../requirements/03-forecast-interface-adherence.md)
- Forecast evaluation. [CRPS implementation](../../src/sapphire_flow/services/skill/metrics.py)
- Technical reference. [System architecture](../architecture-context.md) ·
  [Configuration reference](../spec/config-reference.toml) ·
  [Swiss demo quickstart](../deployment-quickstart.md)

## Publish with GitHub Pages

GitHub Pages can publish this site from the same repository using GitHub Actions
as the publishing source. Upload an artifact containing the HTML files in this
directory, `styles.css`, and `hydrosolutions-logo.jpg` at its root, plus any
reviewed public assets added later. This keeps the publishing scope to the files
intended for the site. See the
[GitHub Pages publishing guide](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site#publishing-with-a-custom-github-actions-workflow).

## Public API documentation

Use the [maintained API guide](https://github.com/hydrosolutions/SAPPHIRE_flow/blob/main/docs/api/README.md)
and its synthetic examples as the source for the tutorial. Keep exercises
offline using static responses. Use reserved example hostnames for any
illustrative request snippets. Review the artifact and linked workshop for real
server addresses, credentials, internal routes, and restricted data before
publication. Confirm that the workshop's Drive sharing is intended for the
public audience.

Pages serves the documentation independently of the forecast API. Readers who
need live API access can obtain the address and credentials through their
deployment's access process. Live access continues through the API's existing
authentication and authorization controls.
