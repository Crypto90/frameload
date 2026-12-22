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
│   ├── api/v1/report.php   POST one session report
│   ├── api/v1/compat.php   GET statuses (all, or ?packages=a,b)
│   ├── api/v1/icon.php     POST one icon; icon.php shows the approved ones
│   └── assets/        CSS, JS, images
├── app/               code outside the document root (bootstrap, rating rules, seed list, layout, icons)
│   └── admin.php      the owner's command-line tool
├── data/              the SQLite database (created on the first request), icons/ and icons/waiting/
└── config.sample.php  copy to config.php
```

## Deploy

1. Upload the whole `website/` folder, and point the domain's document root at `website/public`.
   `app/`, `data/` and `config.php` must stay outside the document root (they also carry
   `Require all denied` for Apache in case they end up inside it).
2. `cp config.sample.php config.php` and set `secret` to a long random string
   (`php -r 'echo bin2hex(random_bytes(32)), "\n";'`). Install ids and addresses are stored only as HMACs with it.
3. Make `data/` writable by PHP. The database and the team's test results (`app/seed.php`) are created
   on the first request.
4. Needs the `pdo_sqlite` and `mbstring` extensions, and `gd` to draw uploaded icons anew. HTTPS is expected;
   FrameLoad talks to `https://frameload.crypto90.de`.
5. Fill in `operator` in `config.php`: name, postal address, email (and, if you like, phone), the hosting
   provider and how many days the web server keeps its access logs. The legal notice (`/impressum.php`, § 5 DDG)
   and the privacy policy (`/datenschutz.php`, GDPR) read them from there, so they never reach the repository; until
   they are filled in, both pages show a warning. Set the web server's access-log retention to the days you name.

To update a running site, upload the folder again and keep `config.php` and `data/`. The database gets new columns by
itself on the first request; games it already lists stay on the list, with their titles and icons.

## What the owner decides

`php app/admin.php` on the server shows what is new and waits for a decision; `php app/admin.php help` lists the
commands. Run it as the user PHP runs as (for example `sudo -u www-data php app/admin.php`), so the database files keep
their owner; a user who may not write them is told so. It answers no web request.

- **New games.** A game nobody listed yet is shown and served once 3 headsets have reported it, with at least 24 hours
  between the first and the last report, or once you `approve` it. So a new game waits at least a day under "New games",
  where you can `block` it first. Reports are anonymous, so look at what got onto the list by itself now and then: `hide`
  takes a game off the list and still collects its reports, `block` also refuses them, `show` brings it back. `delete`
  removes it with its reports and icon (and its block, so do not delete what should stay blocked). A new game that never
  got onto the list goes with its last report.
- **Titles.** A new game has its package name as its title until 3 headsets have sent the same title, with at least 24
  hours between the first and the last of them. `approve` and `show` give it the title most headsets sent and say which;
  `rename` gives it yours. After that reports never change it. The tool lists the titles sent for each game without one.
- **Icons.** No uploaded picture is public before you approved it. Uploads wait in `data/icons/waiting/`: look at the
  file, then `icon-approve` or `icon-remove`. A removed icon stays away, whatever is sent later, until `icon-allow`.
  FrameLoad sends an icon as long as `compat.php` has `icon: null` for the game; while one waits, or after
  `icon-remove`, `icon` is the address of a neutral picture (`assets/img/no-icon.svg`), so every released version stops
  sending. (Up to 1.6.0 FrameLoad also sends the icon of a game that is not on the list with each report. The site
  ignores it; stopping that would mean naming the game in the public list.) `icon-remove` also ends the sending for a
  game whose icon the site always refuses, an engine's default one.
- **The team's results.** Reports never change the settings in `app/seed.php`. Where headsets did better with others,
  the tool shows it: test the game again and change `seed.php`, or leave it. For a game of the team's list `delete`
  removes only the reports, which brings the team's status back.
- **Learnt settings.** The tool lists every game whose settings come from reports. FrameLoad applies them, so if they look
  wrong, test the game and put it into `seed.php` with your own (`'gpu_driver' => 'default'` keeps the driver as it is).

## Legal pages and data kept

The site sets no cookies, has no tracking and loads nothing from third parties. Reports keep the headset's random
id and the sender's address only as HMACs; `purge_old_data()` (bootstrap.php, at most hourly from the API's
endpoints) blanks the address hash after 24 hours and deletes reports after `REPORT_KEEP_DAYS` (180; they stop
counting after 120). Only results per game and version are published, never a single session: no page or answer names
its length, ending or time, and `updated` is only a day. Results of fewer than 3 headsets in the last 120 days are not
published at all: `games_with_status()` leaves out such a version, and gives such a game no votes, no headset count, no
day of a report and no status but the team's (or `untested`, also when you approved it). Change the privacy policy
(`public/datenschutz.php`) whenever what the site processes or publishes changes, and with a new field in the reports
also the text under **Share compatibility reports** and on the home page.

On nginx, deny `app/`, `data/` and dotfiles yourself and add the headers from `public/.htaccess`.

Run it locally: `php -S 127.0.0.1:8099 -t website/public`.

## How the status is decided

A session is rated in `app/status.php` (FrameLoad shows the same rating, `compat_reports.rating`):
**working** when it showed its picture, ran at least 2 minutes and ended normally without FrameLoad changing
a setting; **not working** when it could not start, ended within 5 minutes without ever showing a picture, or crashed or
hung within its first minute without FrameLoad changing a setting; **partial** otherwise.
A game's status counts each headset's latest session of the last 120 days (60 % decides) and needs 3 headsets; once 3
headsets played the newest version, that version's sessions alone decide.

**A game the team tested keeps the team's status until at least 5 headsets have reported another result, with at least
24 hours between the first and the last of those reports, and at least 3 headsets had already outvoted the team 24 hours
ago.** Only the reports against the team count here, by the time the site received them. So many reports at once change
nothing, whatever older ones the game has, and an update that breaks a game still shows within days. The same goes for
the newest version's own verdict. `compat.php` names a tested game's version only when at least 5 headsets back that
version's status in the same way, with the team or against it, because FrameLoad shows a version's own status from 3
headsets. The rule is `reports_decide()` in `app/status.php`, its numbers are `TEAM_MIN_HEADSETS` and `ONE_DAY`.

**Settings**: the team's foveation and graphics driver settings always win. A game without them gets settings learnt
from reports once at least 5 headsets (`SETTINGS_MIN_HEADSETS`) played well with them, with at least 24 hours between the
first and the last of those good sessions.

To update the team's results, edit `CURATED` in `app/seed.php` and upload it: the site applies the list again whenever
it changes.

## Tests

`python3 -m unittest tests.test_website` in the repository runs the site on a local PHP server with a database of its
own, together with FrameLoad's client. It is skipped where PHP is missing.
