<?php
// Game icons: the icon FrameLoad has for a game, uploaded once per game. Every upload waits in
// ICON_WAITING_DIR until the owner approves it (app/admin.php icon-approve), which moves it to ICON_DIR; an icon the
// owner removed stays away (games.icon_blocked). Stored outside the document root and served by public/icon.php.
declare(strict_types=1);

const ICON_DIR = DATA_DIR . '/icons';
const ICON_WAITING_DIR = ICON_DIR . '/waiting';
const NO_ICON = '/assets/img/no-icon.svg'; // a neutral tile, see icon_answer()
const ICON_SIZE = 128;            // re-encoded to this square size when GD is available
const ICON_MAX_BYTES = 262144;    // what an upload may be before decoding
const ICON_TYPES = [IMAGETYPE_PNG => 'png', IMAGETYPE_WEBP => 'webp', IMAGETYPE_JPEG => 'jpg'];
// Launcher icons an engine puts into apps that set none: they would show the engine, not the game.
// 8 x 8 average hashes (icon_hash); an upload without colours within DEFAULT_ICON_DISTANCE bits of one is refused.
const DEFAULT_ICONS = [
    '00003c3c3c3c0000', // Unity's default app icon (white cube on black): TriptoVR, QuestCraft, SKYBOX
];
const DEFAULT_ICON_DISTANCE = 8;
const DEFAULT_ICON_COLOUR = 12; // of 255: those icons are grey, and a game's own logo of that shape seldom is

function icon_file(string $package, string $dir = ICON_DIR): ?string
{
    if (!valid_package($package)) {
        return null;
    }
    foreach (ICON_TYPES as $ext) {
        $path = "$dir/$package.$ext";
        if (is_file($path)) {
            return $path;
        }
    }
    return null;
}

function icon_url(string $package): ?string
{
    $file = icon_file($package);
    return $file ? '/icon.php?package=' . rawurlencode($package) . '&v=' . filemtime($file) : null;
}

/**
 * A game's `icon` in compat.php. FrameLoad sends its icon as long as this is null, so a game whose icon waits for
 * approval or was removed gets a neutral tile instead: every released version then stops sending.
 */
function icon_answer(string $package, bool $blocked): ?string
{
    return icon_url($package) ?? ($blocked || icon_file($package, ICON_WAITING_DIR) ? NO_ICON : null);
}

/** 64-bit average hash of an image (8 x 8 greys, each bit: brighter than the mean), as 16 hex digits; '' with colours. */
function icon_hash(GdImage $src): string
{
    $small = imagecreatetruecolor(8, 8);
    imagefill($small, 0, 0, imagecolorallocate($small, 0, 0, 0)); // transparent areas count as black
    imagecopyresampled($small, $src, 0, 0, 0, 0, 8, 8, imagesx($src), imagesy($src));
    $greys = [];
    $colour = 0;
    for ($y = 0; $y < 8; $y++) {
        for ($x = 0; $x < 8; $x++) {
            $c = imagecolorat($small, $x, $y);
            $rgb = [($c >> 16) & 255, ($c >> 8) & 255, $c & 255];
            $colour += max($rgb) - min($rgb);
            $greys[] = $rgb[0] * 0.299 + $rgb[1] * 0.587 + $rgb[2] * 0.114;
        }
    }
    if ($colour / 64 > DEFAULT_ICON_COLOUR) {
        return '';
    }
    $mean = array_sum($greys) / 64;
    $hex = '';
    foreach (array_chunk($greys, 4) as $nibble) {
        $value = 0;
        foreach ($nibble as $grey) {
            $value = ($value << 1) | ($grey > $mean ? 1 : 0);
        }
        $hex .= dechex($value);
    }
    return $hex;
}

function is_default_icon(GdImage $src): bool
{
    $hash = icon_hash($src);
    foreach ($hash === '' ? [] : DEFAULT_ICONS as $known) {
        $distance = 0;
        for ($i = 0; $i < 16; $i++) {
            $distance += substr_count(decbin(hexdec($hash[$i]) ^ hexdec($known[$i])), '1');
        }
        if ($distance <= DEFAULT_ICON_DISTANCE) {
            return true;
        }
    }
    return false;
}

/**
 * Stores a game's first icon to wait for approval. Returns '' on success, else why it was refused.
 * Only an image of a plausible icon shape is kept; with GD it is decoded and written anew as a PNG,
 * so nothing but pixels survives.
 */
function save_icon(string $package, string $bytes): string
{
    if (!valid_package($package)) {
        return 'invalid package';
    }
    if ($bytes === '' || strlen($bytes) > ICON_MAX_BYTES) {
        return 'the icon must be an image of at most 256 KB';
    }
    $info = @getimagesizefromstring($bytes);
    if (!$info || !isset(ICON_TYPES[$info[2]])) {
        return 'the icon must be a PNG, WebP or JPEG image';
    }
    [$w, $h] = $info;
    if ($w < 48 || $h < 48 || $w > 1024 || $h > 1024 || abs($w - $h) > max($w, $h) * 0.1) {
        return 'the icon must be roughly square, 48 to 1024 pixels';
    }
    if (!is_dir(ICON_WAITING_DIR)) {
        mkdir(ICON_WAITING_DIR, 0750, true);
    }
    $target = ICON_WAITING_DIR . "/$package.png";
    if (function_exists('imagecreatefromstring')) {
        $src = @imagecreatefromstring($bytes);
        if (!$src) {
            return 'the image could not be read';
        }
        if (is_default_icon($src)) {
            return "this is an engine's default icon, not the game's";
        }
        $dst = imagecreatetruecolor(ICON_SIZE, ICON_SIZE);
        imagealphablending($dst, false);
        imagesavealpha($dst, true);
        imagefill($dst, 0, 0, imagecolorallocatealpha($dst, 0, 0, 0, 127));
        imagecopyresampled($dst, $src, 0, 0, 0, 0, ICON_SIZE, ICON_SIZE, $w, $h);
        $tmp = $target . '.tmp';
        $ok = imagepng($dst, $tmp, 9);
        if (!$ok || !rename($tmp, $target)) {
            @unlink($tmp);
            return 'the icon could not be stored';
        }
        return '';
    }
    // Without GD the validated original is kept, under the extension of what it really is.
    $target = ICON_WAITING_DIR . "/$package." . ICON_TYPES[$info[2]];
    return file_put_contents($target, $bytes, LOCK_EX) === false ? 'the icon could not be stored' : '';
}

/** Rate limit shared by both ways of uploading: true when this sender may upload one more, which then counts. */
function icon_upload_allowed(PDO $pdo, string $sender): bool
{
    $pdo->exec('CREATE TABLE IF NOT EXISTS icon_uploads (ip_hash TEXT NOT NULL, created_at INTEGER NOT NULL)');
    if (over_limit($pdo, 'icon_uploads', $sender, (int)config()['icon_uploads_per_hour_per_ip'])) {
        return false;
    }
    $pdo->prepare('INSERT INTO icon_uploads (ip_hash, created_at) VALUES (?, ?)')->execute([$sender, time()]);
    return true;
}

/** Deletes the icons, public and waiting, of games that are gone (upkeep). */
function delete_icons_without_game(PDO $pdo): void
{
    $games = array_flip($pdo->query('SELECT package FROM games')->fetchAll(PDO::FETCH_COLUMN));
    foreach ([ICON_DIR, ICON_WAITING_DIR] as $dir) {
        foreach (glob("$dir/*.*") ?: [] as $file) {
            if (!isset($games[pathinfo($file, PATHINFO_FILENAME)]) && in_array(pathinfo($file, PATHINFO_EXTENSION), ICON_TYPES, true)) {
                @unlink($file);
            }
        }
    }
}

/** An icon sent with a report or on its own: base64 in JSON. '' when it now waits for approval, else why not. */
function accept_icon_upload(PDO $pdo, string $package, mixed $encoded, string $sender): string
{
    if (!is_string($encoded) || $encoded === '') {
        return 'no icon';
    }
    if (!is_listed($pdo, $package)) {
        return 'only listed games get an icon';
    }
    if (icon_file($package)) {
        return 'this game already has an icon';
    }
    if (icon_file($package, ICON_WAITING_DIR)) {
        return 'this game already has an icon waiting for approval';
    }
    $blocked = $pdo->prepare('SELECT icon_blocked FROM games WHERE package = ?');
    $blocked->execute([$package]);
    $isBlocked = (bool)$blocked->fetchColumn();
    $blocked->closeCursor();  // an open read would make icon_upload_allowed() fail while another report is being stored
    if ($isBlocked) {
        return 'this game shows no icon';
    }
    if (!icon_upload_allowed($pdo, $sender)) {
        return 'too many icons, try later';
    }
    $bytes = base64_decode($encoded, true);
    if ($bytes === false) {
        return 'the icon must be base64';
    }
    $error = save_icon($package, $bytes);
    if ($error === '') {
        list_changed($pdo); // compat.php says at once that no other is wanted
    }
    return $error;
}
