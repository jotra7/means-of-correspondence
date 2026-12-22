<?php
// Extra Roundcube settings. The image includes this file after its own
// settings (mounted at /var/roundcube/config/moc.inc.php).

$moc_host = getenv('MOC_HOSTNAME');

// Default to the mounted child skin. Leave the user's skin preference intact.
$config['skin'] = 'moc';
$config['moc_account_url'] = 'https://' . $moc_host . '/me';

// Sign in and send through Stalwart inside the Docker network. The
// certificate is always checked against the mail hostname.
$moc_tls = [
    'ssl' => [
        'verify_peer' => true,
        'verify_peer_name' => true,
        'peer_name' => $moc_host,
    ],
];
$config['imap_host'] = 'ssl://stalwart:993';
$config['imap_conn_options'] = $moc_tls;
$config['smtp_host'] = 'ssl://stalwart:465';
$config['smtp_user'] = '%u';
$config['smtp_pass'] = '%p';
$config['smtp_conn_options'] = $moc_tls;

// The login form takes the full address.
$config['username_domain'] = '';
$config['login_lc'] = 2;

// Webmail has its own hostname and serves at its root. Its cookies stay on
// that hostname (no cookie domain), at path /. Roundcube trusts X-Forwarded-*
// only from Caddy.
$config['request_path'] = '/';
$config['session_path'] = '/';
$config['session_domain'] = '';
$config['use_https'] = true;
$config['proxy_whitelist'] = ['10.213.71.2'];
$config['trusted_host_patterns'] = [preg_quote(getenv('MOC_WEBMAIL_HOSTNAME'), '/')];

// Stalwart sees every webmail sign-in from this container's address, which
// it never blocks. Wrong passwords are limited two ways. Roundcube's own limit
// counts per account: 3 wrong passwords a minute, and only for accounts that
// have signed in before. The moc_limit plugin asks the front to count every
// sign-in per client address (10 in 15 minutes).
$config['login_rate_limit'] = 3;
// A member sign-in lasts an hour on both sites. Run the handoff before
// moc_limit so a login from the member form is counted by webmail too.
$config['session_lifetime'] = 60;
$config['plugins'][] = 'moc_sso';
$config['plugins'][] = 'moc_limit';

// Vacation replies on. Forwarding off: no Forward page, no redirect action in
// the filter form, no way to write a script by hand. A hand-made request can
// still store a redirect; Stalwart refusing to run one is the safeguard
// against forwarding.
$config['plugins'][] = 'managesieve';
$config['managesieve_host'] = 'tls://stalwart:4190';
$config['managesieve_conn_options'] = $moc_tls;
$config['managesieve_vacation'] = 1;
$config['managesieve_forward'] = 0;
$config['managesieve_disabled_actions'] = ['redirect'];
$config['managesieve_raw_editor'] = false;
