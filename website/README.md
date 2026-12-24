# FrameLoad website

The site at **https://frameload.crypto90.de**: a landing page, the community compatibility list, a page per
game, and the reporting API FrameLoad uses (`frameload/manager/compat_reports.py`).

Plain PHP 8.1+ with SQLite (PDO). No framework, no build step, no database server, no third-party requests.

```
website/
├── public/            ← the web server's document root
│   ├── index.php      landing page + compatibility list
│   ├── game.php       one game: status, best settings, votes of the headsets (from 3 on)
│   ├── api.php        API documentation
│   ├── impressum.php, datenschutz.php   legal notice and privacy policy (German and English)
│   ├── api/v1/report.php   POST one session report
│   ├── api/v1/compat.php   GET statuses (all, or ?packages=a,b)
│   ├── api/v1/icon.php     POST one icon; icon.php shows the approved ones
│   ├── sitemap.php, robots.txt   for search engines
│   └── assets/        CSS, JS, images
├── app/               code outside the document root
│   ├── bootstrap.php  settings, database and its upkeep, hourly limits
│   ├── status.php     rating rules: reports become a status and settings
│   ├── list.php       the list as it is sent, and its cache
│   ├── seed.php       the team's test results, and the games the site leaves out
│   ├── icons.php, layout.php
│   └── admin.php      the owner's command-line tool
├── data/              the SQLite database (created on the first request), icons/, icons/waiting/, cache/, secret.php
└── config.sample.php  copy to config.php
```

## Deploy

1. Upload the whole `website/` folder, and point the domain's document root at `website/public`.
   `app/`, `data/` and `config.php` must stay outside the document root (`.htaccess` files deny them on Apache in case
   they end up inside it).
2. `cp config.sample.php config.php` and set `secret` to a long random string
   (`php -r 'echo bin2hex(random_bytes(32)), "\n";'`). Install ids and addresses are stored only as HMACs with it.
   While it is missing or still the sample's, the site makes a key of its own for the addresses (`data/secret.php`).
   Do not change the secret of a running site: every headset would count as a new one beside its older reports.
3. Make `data/` writable by PHP. The database and the team's test results (`app/seed.php`) are created
   on the first request.
4. Needs the `pdo_sqlite` and `mbstring` extensions (without them every page answers 503 and the server's error log
   says which is missing), and `gd` to draw uploaded icons anew. HTTPS is expected; FrameLoad talks to
   `https://frameload.crypto90.de`. On another domain set `site_url`, and behind a reverse proxy `trusted_proxies`. Errors
   go to the server's error log, never to visitors (the site switches PHP's `display_errors` off by itself).
5. Fill in `operator` in `config.php`: name, postal address, email (and, if you like, phone), the hosting
   provider and how many days the web server keeps its access logs. The legal notice (`/impressum.php`, § 5 DDG)
   and the privacy policy (`/datenschutz.php`, GDPR) read them from there, so they never reach the repository; until
   they are filled in, both pages show a warning. Set the web server's access-log retention to the days you name.

To update a running site, upload the folder again and keep `config.php` and `data/`. The database gets new columns by
itself on the first request; games it already lists stay on the list, with their titles and icons.

**Backup:** copy `config.php` and `data/` (`cache/` is not needed). While the site runs, take the database with
`sqlite3 data/frameload.sqlite ".backup copy.sqlite"`: a plain copy can miss what is still in the `-wal` file. A backup
keeps what the site has deleted since, so delete it when you no longer need it.

## What the owner decides

`php app/admin.php` on the server shows what is new and waits for a decision; `php app/admin.php help` lists the
commands. Run it as the user PHP runs as (for example `sudo -u www-data php app/admin.php`), so the database files keep
their owner; a user who may not write them is told so. It answers no web request.

- **What changes within 24 hours.** A report counts only once the site has had it for 24 hours (see below). Before that
  the tool shows what the waiting reports will change: new games that go on the list, statuses and learnt settings. So
  look in once a day.
- **New games.** A game nobody listed yet is shown and served once 3 headsets have reported it, or once you `approve`
  it. `block` what should not be there. Reports are anonymous, so look at what got onto the list by itself now and then:
  `hide` takes a game off the list and still collects its reports, `block` also refuses them, `show` brings it back.
  `delete` removes it with its reports and icon (and its block, so do not delete what should stay blocked). A new game,
  and one that got onto the list by itself, goes with its last report; games of the team's list and those you decided
  about stay.
- **Titles.** A new game has its package name as its title until 3 headsets have sent the same title. `approve` and
  `show` give it the title most headsets sent (its package name if none did) and say which; `rename` gives it yours.
  After that reports never change it. The tool lists the titles sent for each game without one.
- **Icons.** No uploaded picture is public before you approved it. Uploads wait in `data/icons/waiting/`: look at the
  file, then `icon-approve` or `icon-remove`. A removed icon stays away, whatever is sent later, until `icon-allow`.
  FrameLoad sends an icon as long as `compat.php` has `icon: null` for the game; while one waits, or after
  `icon-remove`, `icon` is the address of a neutral picture (`assets/img/no-icon.svg`), so every released version stops
  sending. (Up to 1.6.0 FrameLoad also sends the icon of a game that is not on the list with each report. The site
  ignores it; stopping that would mean naming the game in the public list.) `icon-remove` also ends the sending for a
  game whose icon the site always refuses, an engine's default one.
- **What the site leaves out.** `LEFT_OUT` in `app/seed.php` names unofficial ports and changed copies of commercial
  games. The site hides them whatever headsets report; `show` puts one on the list all the same, and that stays. `delete`
  removes only the reports and the icon of such a game: it stays hidden, or blocked.
- **The team's results.** Reports never change the settings in `app/seed.php`. Where headsets did better with others,
  the tool shows it: test the game again and change `seed.php`, or leave it. For a game of the team's list `delete`
  removes only the reports, which brings the team's status back.
- **Learnt settings.** The tool lists every game whose settings come from reports. FrameLoad applies them, so if they look
  wrong, test the game and put it into `seed.php` with your own (`'gpu_driver' => 'default'` keeps the driver as it is).

## Legal pages and data kept

The site sets no cookies, has no tracking and loads nothing from third parties. Reports keep the headset's random
id and the sender's address only as HMACs; `upkeep()` (bootstrap.php, once an hour, by whichever request comes first)
blanks the address hash after 24 hours and deletes reports after `REPORT_KEEP_DAYS` (180; they stop counting after 120).
FrameLoad asks for the list all day, so it needs no cron job; for a site that may see no request for a day, run
`php app/admin.php` from one, which does the same.
Only results per game and version are published, never a single session: no page or answer names its length, ending or
time, and `updated` is only a day. Results of fewer than 3 headsets are not published at all: `games_with_status()`
leaves out such a version, and gives such a game no votes, no headset count, no day of a report and no status but the
team's (or `untested`, also when you approved it). Change the privacy policy (`public/datenschutz.php`) whenever what
the site processes or publishes changes, and with a new field in the reports also the text under **Share compatibility
reports** and on the home page.

On nginx, deny `app/`, `data/` and dotfiles yourself and add the headers from `public/.htaccess`.

Run it locally: `php -S 127.0.0.1:8099 -t website/public`, with `site_url` set to that address in `config.php`.

## Limits and the cache

One address may send `reports_per_hour_per_ip` reports an hour (120), an IPv6 connection (its /64) counting as one address
and a whole /48 as five. Icons have a limit of their own, which refused ones use up, too. `report.php` and `icon.php` take
only JSON that no web page sent; anybody may read `compat.php`, from web pages, too.

Working out the list reads all reports, so `app/list.php` keeps it in `data/cache/` for up to five minutes. What `app/admin.php`
changes shows at once: it calls `list_changed()`, after which nothing kept so far is served. If you change the database by
hand, run `php app/admin.php` afterwards, or wait five minutes.

FrameLoad reads at most 4 MB of `compat.php`, so the list stays below that (`LIST_MAX_BYTES`): should it ever grow longer, the
games with the fewest headsets are left out, and `app/admin.php` names them.

## How the status is decided

A session is rated in `app/status.php` (FrameLoad shows the same rating, `compat_reports.rating`):
**working** when it showed its picture, ran at least 2 minutes and ended normally without FrameLoad changing
a setting; **not working** when it could not start, ended within 5 minutes without ever showing a picture, or crashed or
hung within its first minute without FrameLoad changing a setting; **partial** otherwise.

**A short look decides nothing.** A session that showed its picture and ended normally within 2 minutes says nothing about the
game (somebody checked something, or started the wrong one). It is rated partial, but it is passed over: the headset's
session before it goes on speaking for that headset (`short_look()`).

**A report counts for anything public only once the site has had it for 24 hours, and then the numbers of headsets
apply.** So many reports at once change nothing for a day, and `php app/admin.php` shows meanwhile what they will change.
Of each headset the latest report that counts and is no short look is taken: its older one until the newer one counts.
The latest is the session that ended last, not the report that arrived last: FrameLoad sends a report that did not get
through after the next one that does.
Reports older than 120 days no longer count.

| What | Headsets |
|---|---|
| The results of a game or of one of its versions show, and decide its status (60 % working or 60 % not working, else partial) | 3 |
| One version's results alone decide the game's status: the newest with enough headsets | 3 on that version, and a fifth of the game's |
| A new game goes on the list, or gets the title they sent (`upkeep()`, once an hour, without a cron job) | 3 |
| A game the team tested gets another status than the team's | 5 with another result |
| Settings are recommended, for a game without foveation or graphics driver settings from the team | 5 that played well with them |

The filter is `counting()` in `app/status.php`, where the numbers are too. `compat.php` names a tested game's version with
another status than the team's only from those 5 headsets on, because FrameLoad shows a version's own status from 3.

To update the team's results, edit `CURATED` in `app/seed.php` and upload it: the site applies the list again whenever
it changes. A game you remove from it loses the team's result and stays on the list only when 3 headsets reported it.

## Tests

`python3 -m unittest tests.test_website` in the repository runs the site on a local PHP server with a database of its
own, together with FrameLoad's client, and checks every PHP file. It is skipped where PHP is missing, except in CI.
