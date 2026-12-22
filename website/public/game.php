<?php
declare(strict_types=1);
require __DIR__ . '/../app/bootstrap.php';
require __DIR__ . '/../app/layout.php';

$package = (string)($_GET['package'] ?? '');
$game = valid_package($package) ? (games_with_status([$package])[$package] ?? null) : null;
if (!$game) {
    http_response_code(404);
    page_start('Game not found', 'This game is not on the FrameLoad compatibility list.');
    echo '<section class="wrap page-narrow"><h1>Not on the list yet</h1><p class="muted">A game appears here once ' . LISTING_MIN_HEADSETS . ' headsets have reported it, with at least 24 hours between the first and the last report. <a href="/#compatibility">Back to the compatibility list</a>.</p></section>';
    page_end();
    exit;
}

$settings = settings_text($game['settings']);
page_start($game['title'], "{$game['title']} on the Steam Frame: " . STATUSES[$game['status']]['label'] . '. ' . ($game['note'] ?: ''), 'compat');
?>
<section class="wrap game-page">
  <a class="back" href="/#compatibility">← Compatibility list</a>
  <div class="game-head">
    <?= game_avatar($game['package'], $game['title'], true) ?>
    <div>
      <h1><?= h($game['title']) ?></h1>
      <p class="muted mono"><?= h($game['package']) ?><?= $game['engine'] ? ' · ' . h($game['engine']) : '' ?></p>
    </div>
    <div class="game-status"><?= status_pill($game['status']) ?></div>
  </div>

  <div class="grid-2">
    <article class="card">
      <h2>On the Steam Frame</h2>
      <p><?= h($game['note'] ?: STATUSES[$game['status']]['blurb']) ?></p>
      <?php if ($settings): ?>
        <h3>Best settings</h3>
        <ul class="tags tags-block"><?php foreach ($settings as $s): ?><li class="tag"><?= h($s) ?></li><?php endforeach; ?></ul>
        <p class="muted"><?= $game['settings_source'] === 'reports'
            ? 'Learnt from headsets\' reports: the settings at least ' . SETTINGS_MIN_HEADSETS . ' headsets played well with, over at least 24 hours, for this game\'s newest version. FrameLoad applies them by itself, matched to the installed version.'
            : 'From the team\'s test. FrameLoad applies them by itself.' ?></p>
        <p class="muted small">Set them in FrameLoad: the game's page, then Settings.</p>
      <?php endif; ?>
      <?php if ($game['tested_at']): ?>
        <p class="muted small">Team test <?= h(date('j M Y', $game['tested_at'])) ?> with FrameLoad <?= h($game['tested_frameload']) ?><?= $game['tested_version'] ? ', game version ' . h($game['tested_version']) : '' ?>.</p>
      <?php endif; ?>
    </article>
    <article class="card">
      <h2>Community reports</h2>
      <?php if ($game['reports']): ?>
        <div class="breakdown">
          <?php foreach (['working', 'partial', 'broken'] as $k): ?>
            <div class="bar-row">
              <span><?= h(STATUSES[$k]['label']) ?></span>
              <span class="bar"><i class="v-<?= $k ?>" style="width: <?= round(100 * $game['votes'][$k] / max(1, $game['reports'])) ?>%"></i></span>
              <span class="num"><?= $game['votes'][$k] ?></span>
            </div>
          <?php endforeach; ?>
        </div>
        <p class="muted small"><?= $game['reports'] ?> headset<?= $game['reports'] === 1 ? '' : 's' ?> in the last 120 days<?= $game['fps'] ? ', about ' . $game['fps'] . ' fps' : '' ?>. <?= $game['curated'] !== null
            ? 'The team\'s test decides the status. It changes only once at least ' . TEAM_MIN_HEADSETS . ' headsets have reported another result, over at least 24 hours.'
            : 'They decide the status, and with ' . STATUS_MIN_HEADSETS . ' or more on the newest version, that version\'s alone.' ?></p>
        <?php if (count($game['status_by_version']) > 1 || $game['status_version'] !== null): ?>
        <h3>By version</h3>
        <ul class="tags tags-block">
          <?php foreach ($game['status_by_version'] as $version => $v): ?>
            <li class="tag">Version <?= h((string)$version) ?>: <?= h(STATUSES[$v['status']]['label']) ?> · <?= (int)$v['reports'] ?> headset<?= $v['reports'] === 1 ? '' : 's' ?></li>
          <?php endforeach; ?>
        </ul>
        <?php endif; ?>
      <?php else: ?>
        <p class="muted">Fewer than <?= STATUS_MIN_HEADSETS ?> headsets have reported this game in the last 120 days, so there are no results to show yet. Play it with <em>Share compatibility reports</em> turned on in FrameLoad, and your session counts here.</p>
      <?php endif; ?>
    </article>
  </div>
</section>
<?php page_end();
