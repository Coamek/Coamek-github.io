# Instagram photo sync

The importer checks **@oamekphotography every six hours**, at minute 17 UTC, and adds categorized still photos to the portfolio. Each run saves optimized JPEGs in this repository and publishes the static site through GitHub Pages. Visitors do not need Instagram or a login to see the imported photos.

The files alone do not establish an Instagram connection. Complete the setup below and verify a successful first run before treating the sync as active.

## Connect Instagram and enable publishing

1. Use the Creator or Business account for **@oamekphotography**. In the [Meta App Dashboard](https://developers.facebook.com/apps/), select the app's **Instagram API with Unified Login** setup and the business portfolio containing this Instagram account. This setup requires a business portfolio; a Facebook Page and Page permissions are not required. See Meta's [Unified Login setup guide](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/get-started).
2. Under **Generate access tokens**, select **@oamekphotography** and generate its token. The token type for Unified Login is **Business Integration System User Access Token**, also shown as **System-user access token (SUAT)**. The importer needs only **`instagram_basic`**, which reads the account's profile and media. Use a configuration limited to that permission; publishing, messaging, ads, and comment-management permissions are not needed. See [Unified Login permissions](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/permissions).
3. In [this repository's Actions secrets](https://github.com/Coamek/Coamek-github.io/settings/secrets/actions), create or update the existing repository secret named **`INSTAGRAM_ACCESS_TOKEN`** with that token. The secret name stays the same for Unified Login. Enter the token only in GitHub's secret field; keep it out of source files, issue comments, and chat.
4. Merge or push the sync files to **`main`**. In [Settings → Pages](https://github.com/Coamek/Coamek-github.io/settings/pages), select **GitHub Actions** as the build and deployment source. Keep the existing custom domain, `connoroamek.me`.
5. Open [Actions](https://github.com/Coamek/Coamek-github.io/actions), select **Sync Instagram and publish portfolio**, and choose **Run workflow** on `main`. Confirm both the `sync` and `deploy` jobs succeed, then check the live Photography page and `data/instagram-photos.json`.

The current account configuration in `data/instagram-config.json` uses **`"login_method": "unified"`** and Instagram account ID **`17841477718206518`**. Requests go to `graph.facebook.com/v27.0/17841477718206518`, including its `/media` edge. Unified Login's `/me` identifies the system user; the importer uses the configured Instagram account ID to read the profile and photos. To connect a different account later, obtain its ID through [assigned Instagram accounts](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/get-started#instagram-account-ids) and update the account ID and username together.

The workflow needs permission to commit generated photos to `main` and deploy to the `github-pages` environment. Repository rules must allow those actions. It uses GitHub's built-in workflow token; no GitHub personal access token is needed. New site-source pushes also publish through this workflow using already saved photos; they do not contact Instagram or require its secret. Scheduled runs with no changes do not redeploy.

## Token lifetime and connection errors

Unified Login token expiration depends on the configuration selected in Meta's dashboard. Check the **configuration preview's expiration**, then replace the repository secret before that token expires. Reconnect the account and update the secret if the token is revoked, the app is removed from its business portfolio, or the Instagram account moves to another portfolio. The importer does not manage business-portfolio tokens or rewrite GitHub secrets. See Meta's [authentication and token lifetime documentation](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/authentication).

For an HTTP 401 or token-authentication error, check that the secret contains the token generated for this app and account, that `login_method` is `unified`, and that `instagram_account_id` is `17841477718206518`. Unified Login tokens use **`graph.facebook.com`**. A token generated for the separate Instagram Login setup uses **`graph.instagram.com`** and a different permission family; mixing these setups can produce authentication errors. Keep the existing secret name and match its token to the configured login method.

The importer also retains support for an existing Instagram Login integration using `"login_method": "instagram"`, an Instagram User token, and `instagram_business_basic`. Its long-lived tokens have a 60-day lifetime and follow that setup's own [token renewal instructions](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/business-login#long-lived-access-tokens). This legacy option is separate from the current Unified Login configuration.

A missing, expired, or revoked credential makes a scheduled/manual sync fail visibly while the published gallery stays available. Enable GitHub Actions failure notifications for the repository. GitHub may also pause scheduled workflows in public repositories after 60 days without repository activity; re-enable the workflow if that happens.

## How photos are categorized

The importer uses the caption and hashtags. For a reliable category, add exactly one of these hashtags to the Instagram caption:

| Hashtag | Portfolio category |
| --- | --- |
| `#portfolio_basketball` | Basketball Photos |
| `#portfolio_hockey` | Hockey Photos |
| `#portfolio_media_day` | Media Day Photos |
| `#portfolio_personal` | Personal Photos |

Without a portfolio hashtag, clear basketball, hockey, Media Day, or personal/travel/nature keywords can supply the category. Media Day takes precedence over sport keywords. Meta may omit a caption; the importer can then use the image's alternative text. If neither supplies a clear category, the image needs an ID override. Unknown captions, conflicting portfolio hashtags, and mixed sport captions are recorded in **`data/instagram-photos.json` → `pending`** for review and are not added to a guessed category. The script does not use image recognition.

To resolve a post or set an exception, edit **`data/instagram-config.json` → `category_overrides`**. Use an Instagram media ID from the saved manifest and one of `basketball`, `hockey`, `media-day`, `personal`, or `skip`:

```json
{
  "category_overrides": {
    "REPLACE_WITH_POST_ID": "basketball",
    "REPLACE_WITH_CHILD_IMAGE_ID": "media-day",
    "REPLACE_WITH_ANOTHER_POST_ID": "skip"
  }
}
```

Preserve the config's other fields. A child image override can put one slide of a carousel into a different category. A post-level `skip` excludes its whole carousel. Commit the config change and run the workflow again. Do not put access tokens in this file.

## Import behavior

- The Photography page shows all covers in one shared grid, newest event or shoot date first, with one cover per basketball game, hockey game, or Media Day shoot, plus one combined Personal gallery. Galleries are interleaved without category sections; undated collections appear last. Each cover uses its first photograph and links to a complete static gallery with a photo count, existing image viewer, and links back to its cover. The "Find a gallery" index uses the same date order and links directly to every gallery. Cards and links work without JavaScript. Media Day portrait captions and the original shoot description are preserved on the shoot's page.
- Every sync, including `--render-only`, creates or refreshes imported cover cards and gallery pages together. Game URLs use the category, event date, and title so additional posts for the same event update its existing page. Media Day posts become collections at `photography-media-day-gallery-<post-id>.html`; their titles and optional shoot dates come from captions. All Personal posts appear together at `photography-personal-gallery-collection.html`, preserving each carousel's portrait and landscape order, followed by the original curated photographs stored in `data/photography-personal.html`. Other hand-curated galleries live in their own HTML pages; their cover cards carry `data-curated-gallery` inside the shared `photography:galleries` markers and survive every render. GitHub Actions commits all new photography gallery pages and the public packager includes their referenced photos automatically. No new account setup or credentials are needed.
- Gallery photographs keep their natural proportions and follow their saved sequence in rows that span the full gallery width. Each row has a shared image height; heights vary between rows to form a complete rectangle, including the final row. The layout balances all rows together to avoid an oversized leftover image. Phones show one full-width photograph at a time. Photos remain uncropped in both the gallery and enlarged viewer. The same layout applies to future imports.
- The Best Hits category appears above the game galleries as one clickable cover containing four preview images. Its 57 selected photographs come from `assets/photography/best-hits/`, with web exports in `assets/photography/web/best-hits/`. Exports preserve the complete composition, use a maximum edge of 2400 pixels without upscaling, and omit camera metadata. The originals remain untouched and are excluded from the public package. `photography-best-hits.html` initially lists selections newest shoot first, then in shooting sequence; the organizer can replace this with a custom order. This page and the category cover are curated separately from the Instagram markers, so syncs preserve the selection. Add future selections to that gallery and update its count and the category's count together.
- To arrange any photography gallery, run `python scripts/edit_best_hits.py` and open `http://127.0.0.1:8765/_photo-organizer`. Choose a gallery from the picker, drag photos or use the move buttons, then choose **Save order**. The mouse wheel also scrolls while holding a photo. Saving updates the gallery HTML, its category cover, and its sharing image together. Best Hits uses the first four photos for its cover; other galleries use the first photo. **Reset changes** restores the last saved order. The organizer preserves all photos and their metadata and checks for concurrent gallery edits before saving. Independent introduction edits do not block saving. It runs on this computer; publishing still uses the usual Git workflow. Editor scripts and controls are excluded from the public package. The old `/_best-hits-editor` address still works.
- Custom arrangements are stored in `data/photography-orders.json`, keyed by gallery filename and image source. Every authenticated or offline Instagram render reapplies them after generating the gallery pages and updates their covers. New photos are appended after the saved selection; removed images are skipped. Galleries without a custom arrangement continue to use their existing Instagram or curated sequence. Commit the order file alongside the updated HTML when publishing.
- Photos within each post follow the carousel sequence returned by Instagram, saved as zero-based `carousel_position` values. Media IDs are identifiers and are never used to guess slide order. Existing posts acquire these positions on the next authenticated sync; until then, their saved sequence stays stable. Newer posts appear first, and a split slide keeps its top and bottom photographs together at that slide's position. Favorite-photo selections do not override the Instagram sequence.
- Basketball and hockey photos are grouped by game, with an opponent heading and the game date. The caption format `vs. Denver - 11/2/26` (or `at Denver - 11-2-2026`) supplies the event details for future imports. The posting date is never displayed as the game date. Multiple posts with the same game title and date share a group. Games on different dates have separate galleries, including consecutive hockey games against the same opponent. Locally saved photographs can create their own dated game gallery before its authenticated Instagram import. Groups appear newest game first, and each keeps its own balanced photo rows. Existing week-based St. Thomas and Minnesota State URLs redirect to dated pages for their original games.
- `game_overrides` in `data/instagram-config.json` maps a post ID to `{ "title": "Wisconsin vs. Denver", "date": "2026-11-02" }` when a caption needs correction or lacks a game date. The current labels were checked against Wisconsin's official [2026–27 men's basketball schedule](https://uwbadgers.com/sports/mens-basketball/schedule/2026-27) and [2026–27 women's hockey schedule](https://uwbadgers.com/sports/womens-ice-hockey/schedule/2026-27). Curated UW–Parkside photos are from October 10, 2026 and follow [their Instagram carousel](https://www.instagram.com/p/DemboJDEUCS/), with four additional portfolio photos kept afterward. The curated Boston University weekend set combines October 1–2, 2026 and follows [its Instagram carousel](https://www.instagram.com/p/DeXURGPoFnD/).
- Single-image posts and every still image in a carousel can be imported. Videos, Reels, Stories, and video slides are skipped.
- Existing hand-curated photos are preserved in their galleries. Synced covers and Personal posts follow newest-post order. The combined Personal gallery preserves carousel order and the original proportions of both portrait and landscape photographs.
- The Alcatraz Island photograph is pinned as the Personal cover with `data-gallery-cover` on its figure in `data/photography-personal.html`. This also sets the gallery's sharing image and survives new imports without changing photo order.
- Its Alcatraz set is pinned to the beginning of the Personal gallery using `data-gallery-first-post="18090827822491818"`. Curated photographs from that post carry `data-instagram-post-id` and `data-instagram-position`, allowing the original images and synced slides to appear together in sequence before the other Personal photos, including after future imports.
- Instagram media IDs prevent the same imported image from being added on every run. The initial import cannot identify every matching photo already hand-added to the portfolio; use `skip` overrides for historical posts that repeat those photos.
- Regular gallery previews are resized to a maximum edge of 1800 pixels. When a stacked pair is detected, the importer first saves a metadata-free PNG of the full-resolution image supplied by Instagram, before any resizing or JPEG recompression. The two landscape photographs are cropped from that source and saved as separate lossless PNGs at their full available dimensions. There is no upscaling. The cached `-source.png` stays in the repository; only the individual photographs are packaged for the public site. Signed Instagram CDN links and credentials are never saved in the manifest.
- Stacked-pair detection runs automatically on new downloads and on previously saved images, including during `--render-only`. It looks for a strong, abrupt horizontal scene change near the center of a portrait image, with landscape proportions on both sides. It recognized all four confirmed stacked slides in the current collection, including the two Denver slides, without splitting the remaining imported photos. This is conservative pixel analysis, not semantic image recognition; unclear or off-center compositions can need an override.
- `image_splits` remains available for exceptions: its `at` fraction gives the dividing line measured from the top, and optional `alt_top` and `alt_bottom` describe the two photographs. Set an image ID to `false` to keep an ordinary portrait whole. Saved split positions persist across later imports, and missing crop files are restored automatically. Existing composites first split offline use their saved preview pixels; the next authenticated sync downloads their full-resolution Instagram source once and upgrades the crops while preserving the existing preview. Cached full-resolution sources are then reused on later syncs.
- Posts absent from a later API response do not automatically delete saved portfolio photos. The sync is additive. Review the saved manifest when removing old work.
- To include game photographs that were never posted to Instagram, save their web images under `assets/photography/web/` and their `<figure>` elements in a matching gallery file under `data/`. For example, `data/photography-hockey-game-2026-11-15-wisconsin-vs-st-thomas.html` adds photographs to the November 15 St. Thomas game gallery. Include each image's `src`, descriptive `alt`, `width`, `height`, and `loading="lazy"`. Every sync and offline render includes these figures and updates the gallery counts; public packaging includes their referenced images. These extras do not need Instagram media IDs or another Instagram post.
- A figure's optional `data-photo-date="2026-11-15"` must match its gallery date. Add `data-game-title="Wisconsin vs. St. Thomas"` to a figure when locally saved photographs create a gallery before its Instagram import. The November 15 post's nine slides were initially saved from its public Instagram embed while its authenticated import was pending. Those figures carry `data-instagram-post-url` and zero-based `data-instagram-position`; the saved figures take precedence over a matching API slide, preserving their exact crops and both halves of a split slide without duplicates. The two portfolio-only extras have no such post markers and stay visible. The replacement portrait uses the owner's 1350 by 1800 export without cropping or resizing, preserving its 3:4 proportions. It carries `data-gallery-first` and `data-gallery-cover`, making it the first photograph and cover after every sync. Its image carries `data-preserve-framing`, so the cover card follows its natural aspect ratio and does not zoom on hover. The black-and-white referee photograph keeps its original framing. The November 15 split photographs exclude black export-border rows and traces of the neighboring photograph at the split; their full widths and original cached sources are preserved.
- The workflow explicitly deploys Pages after saving photos because commits made with `GITHUB_TOKEN` do not trigger GitHub's usual branch-based Pages build. The packaging step includes only public site files and referenced assets; it leaves original design/photo source files, scripts, setup docs, and import metadata out of the deployed artifact.

## Local checks

For split-photo export borders, an `image_splits` entry can include `trim_rows`,
mapping each half to `[rows_from_top, rows_from_bottom]` at the cached source's
native resolution. For example, `"trim_rows": {"top": [0, 4], "bottom": [2, 2]}`
removes four rows from the end of the top photograph and two rows from each end
of the bottom photograph. Crops keep their full width and use lossless PNGs;
the cached source stays untouched. The manifest records the removed rows and
updated dimensions. Every sync and offline render reapplies the configured
trims, including when an export is missing. Omit a half or set `[0, 0]` to keep
that half untrimmed. The Bemidji State pair uses this setting to exclude its
export border and split seam. The November 29 Union College slide at carousel
position 3 also has an explicit split: its similar ice backgrounds obscure the
scene change. Its full-resolution source is cached, with four rows excluded
from the top export border and three from the beginning of the bottom photo
to remove the blended seam.

The December 11 Minnesota Duluth slide `18140047609579669` also has an explicit
center split. Its similar ice backgrounds hide the scene change from automatic
detection, so the crouching player and the players falling to the ice are
exported as two separate landscape photographs.
The same gallery's black-and-white slides `17923484721470614` and
`18139453501792106` have explicit native-resolution edge trims to remove the
black export row above Murphy and the blended split seams. Their cached sources
and full image widths remain intact.

Use Python 3.11 or newer in a virtual environment:

```sh
python3 -m venv /tmp/portfolio-instagram-venv
/tmp/portfolio-instagram-venv/bin/python -m pip install -r scripts/requirements-instagram.txt
/tmp/portfolio-instagram-venv/bin/python -m unittest discover -s scripts -p 'test_*.py'
/tmp/portfolio-instagram-venv/bin/python scripts/sync_instagram.py --render-only
/tmp/portfolio-instagram-venv/bin/python scripts/package_pages.py --output /tmp/portfolio-public-site
```

`--render-only` regenerates the saved Instagram portions of the gallery without network access or a token. Packaging requires an empty output directory. The separate **Check Instagram importer** workflow runs offline tests for pull requests without Instagram credentials or write permissions.
