---
status: PARTIAL
created: 2026-12-05
title: Publish the SAPPHIRE Flow documentation site
---

# Publish the SAPPHIRE Flow documentation site

The owner authorized implementation on 2026-12-05 after the independent Claude
plan review. The workflow and public file checks are prepared. T3 and T4
record the remaining public-release and company-site steps.

Give CHWRR forecasters, hydrologists, and technical operators a stable public
link to the documentation. Publish the existing HTML and CSS through GitHub
Pages, then add a link from the hydrosolutions Nepal flood forecasting article.

[PR #722](https://github.com/hydrosolutions/SAPPHIRE_flow/pull/722) put the site
on `main` at `f64e5d43e`. The standard project URL returned 404 on 2026-12-04,
and the repository has no Pages publishing workflow. The
[Python for Water Modellers course](https://github.com/mabesa/python-for-water-modellers#for-developers--contributors)
uses the same hosting pattern with a Jupyter Book build. The SAPPHIRE Flow site
is already static, so its publishing workflow can package the files directly.

Use `https://hydrosolutions.github.io/SAPPHIRE_flow/` for the first release,
subject to confirmation from the Pages deployment. This release covers the
docs only. A live dashboard deployment or branded domain would be separate work.

## Phase 1 — Prepare the public site and publishing PR

Keep the content clearance and workflow in one implementation PR. Hold that
PR for the owner's first-publication approval in T3, since its merge can deploy
the site immediately.

### T1 — Clear the release content

- **Outcome.** The static pages and the resources they point to are suitable for
  public readers.
- **Scope.** Review the site and linked CHWRR workshop notebook for credentials,
  internal endpoints, and restricted data. Confirm with the workshop owner that
  its Drive sharing is intended for a public audience. If the notebook cannot
  be cleared, remove its public link from Training and keep the offline API
  example with synthetic data.
- **Verification.** Record the workshop disposition in the implementation PR.
  Check the retained training links in a signed-out browser. Confirm the API
  example runs offline with synthetic responses and uses a reserved example
  hostname if it shows a full URL.
- **Pre-change.** The Training page links to the Drive notebook. The site
  README records public sharing and content review as pending release checks.

### T2 — Add Pages publishing and verify the artifact

- **Outcome.** Changes to the docs on `main` can publish automatically, and the
  exact files to be published can be verified on a PR.
- **Scope.** Add a dedicated workflow to validate the site on PRs, publish
  after changes to the site or workflow reach `main`, and support a manual
  rerun from `main`. Stage the eight HTML files, `styles.css`, and
  `hydrosolutions-logo.jpg` from `docs/site/` at the artifact root. Use the
  reviewed file list so repository files and the contributor README stay out
  of the web artifact. Pin actions by commit SHA per the
  [security standard](../standards/security.md#ci-action-pinning). Give the
  deploy job `pages: write` and `id-token: write` in the `github-pages`
  environment. Run that job only for a push or manual dispatch from `main`.
  PR validation needs only repository read access. Use a
  deploy concurrency group to serialize publications. Document the public URL,
  local preview, and first-release procedure in the repository and site READMEs.
- **Verification.** Compare the artifact manifest against the ten reviewed files.
  Confirm it excludes `README.md` and other contributor files.
  Serve the artifact under `/SAPPHIRE_flow/` and check all pages, relative links,
  anchors, CSS, and the logo. Confirm a PR run validates the files and skips
  deployment. Run the normal repository PR checks.
- **Pre-change.** `main` has the HTML and assets but no workflow that makes them
  available on GitHub Pages.

## Phase 2 — Publish and verify GitHub Pages

### T3 — First public publication

- **Outcome.** The documentation is available over HTTPS without a GitHub login.
- **Scope.** Record T1's workshop disposition, T2's checks, and the owner's
  public-release approval on the implementation PR before merge. A repository
  administrator then selects **GitHub Actions** under **Settings → Pages** and
  limits the `github-pages` environment to deployments from `main`. The owner
  merges the PR to trigger publication. A manual retry uses the workflow that
  is present on `main` after that approved merge. Confirm the workflow's reported
  URL matches the READMEs, and correct any mismatch before T4.
  [GitHub Pages publishing source](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site#publishing-with-a-custom-github-actions-workflow) ·
  [Manual workflow trigger](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch)
- **Verification.** Record the deployed revision, Actions run, and final URL.
  In a signed-out browser, open the homepage, each of the six topic pages,
  and the legacy reference index. Check navigation and assets at phone width,
  and confirm page loads make no requests to a forecast or dashboard host.
  Verify the offline example and retained training links. Check the status of
  `/SAPPHIRE_flow` without a trailing slash and confirm it reaches the same
  homepage.
- **Pre-change.** The candidate public URL returned 404. The address on port
  8765 works only on the machine running the preview.

## Phase 3 — Link from the hydrosolutions website

### T4 — Add and verify the company website link

- **Outcome.** Readers of the Nepal flood forecasting article can open the docs
  in one click.
- **Scope.** Record the owner's approval of the verified T3 URL and link
  placement. Have the Webflow editor add **SAPPHIRE Flow documentation** after
  the paragraph on the collaboration with Nepal’s Department of Hydrology and
  Meteorology in the
  [Nepal article](https://www.hydrosolutions.ch/news/advancing-flood-resilience-in-nepal-hydrosolutions-back-from-project-scoping-visit).
  Use the verified T3 URL as the target. A standard link requires no DNS change.
- **Verification.** Follow the published link in a signed-out browser and
  confirm it opens the docs homepage over HTTPS. Record the article and target
  URLs in the release handoff.
- **Pre-change.** The article describes the forecasting work and has no link to
  the SAPPHIRE Flow documentation.

## Rollback

Revert a faulty site change through the usual PR and verify that Pages serves
the restored version. For a takedown, the repository administrator pauses the
deploy workflow, uses **Unpublish site** in Pages settings, and checks that the
public URL returns 404. The Webflow editor can remove the link until the site is
restored. [Unpublishing GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/unpublishing-a-github-pages-site)

## Dependencies

```json
{
  "T1": [],
  "T2": [],
  "T3": ["T1", "T2"],
  "T4": ["T3"]
}
```
