<?php

/**
 * Pair two host-only sessions. Roundcube still performs the IMAP login,
 * rotates its own session and initializes identities through its usual hooks.
 */
class moc_sso extends rcube_plugin
{
    private const FRONT = 'http://10.213.71.3:8000/internal/sso/';
    private $handoff;
    private $logout_failed = false;
    private $members;

    public function init()
    {
        $this->members = 'https://' . getenv('MOC_HOSTNAME');
        $this->add_hook('startup', [$this, 'startup']);
        $this->add_hook('authenticate', [$this, 'authenticate']);
        $this->add_hook('login_after', [$this, 'login_after']);
        $this->add_hook('login_failed', [$this, 'login_failed']);
        $this->add_hook('ready', [$this, 'ready']);
        $this->add_hook('logout_after', [$this, 'logout_after']);
        $this->add_hook('session_destroy', [$this, 'unlink_session']);
    }

    private function front($action, $fields)
    {
        $context = stream_context_create(['http' => [
            'method' => 'POST',
            'header' => "Content-Type: application/x-www-form-urlencoded\r\n",
            'content' => http_build_query($fields),
            'timeout' => 4,
            'follow_location' => 0,
        ]]);
        $body = @file_get_contents(self::FRONT . $action, false, $context);
        return $body === false ? null : json_decode($body, true);
    }

    private function stop($status, $message)
    {
        http_response_code($status);
        header('Cache-Control: no-store');
        header('Content-Type: text/plain; charset=utf-8');
        exit($message);
    }

    public function startup($args)
    {
        $rc = rcmail::get_instance();
        if ($args['action'] === 'moc-continue' && isset($_SESSION['moc_pending'])
            && empty($_SESSION['user_id']) && $_SERVER['REQUEST_METHOD'] === 'GET') {
            $code = $_SESSION['moc_pending'];
            $rc->session->remove('moc_pending');
        } elseif ($args['action'] === 'moc-signin') {
            // Only the member site can initiate this handoff. No shared cookie.
            $code = $_POST['moc_code'] ?? '';
            if ($_SERVER['REQUEST_METHOD'] !== 'POST'
                || ($_SERVER['HTTP_ORIGIN'] ?? '') !== $this->members
                || !is_string($code) || !preg_match('/^[A-Za-z0-9_-]{43}$/D', $code)
            ) {
                $this->stop(403, 'Invalid sign-in. Return to My account and sign in again.');
            }

            if (isset($_SESSION['user_id'])) {
                // Roundcube has already merged the previous user's preferences
                // into this request. A fresh request starts with site defaults
                // so the new user's special IMAP folders are saved correctly.
                $rc->kill_session();
                $rc->session->regenerate_id(false);
                $_SESSION['moc_pending'] = $code;
                header('Location: /?_task=login&_action=moc-continue', true, 303);
                exit;
            }
        } else {
            return $args;
        }

        $grant = $this->front('redeem', ['code' => $code]);
        if (empty($grant['link']) || !isset($grant['person_id']) || empty($grant['address'])
            || !isset($grant['password'])) {
            $this->stop(403, 'Sign-in expired. Return to My account and sign in again.');
        }

        $this->handoff = $grant;
        $rc->kill_session();
        return ['task' => 'login', 'action' => 'login'];
    }

    public function authenticate($args)
    {
        if ($this->handoff) {
            // The member site has authenticated the form, and a first visit
            // to webmail need not have a Roundcube cookie yet.
            $args['user'] = $this->handoff['address'];
            $args['pass'] = $this->handoff['password'];
            unset($this->handoff['password']);
            $args['cookiecheck'] = false;
            $args['valid'] = true;
        }
        return $args;
    }

    public function login_after($args)
    {
        if ($this->handoff) {
            $this->remember($this->handoff);
            header('Location: ' . $this->members . '/me', true, 303);
            exit;
        }

        // Preserve Roundcube's original local destination for e.g. a compose
        // link. Only complete the handoff after the new cookies are checked.
        $_SESSION['moc_destination'] = $args;
        return ['_task' => 'mail'];
    }

    public function login_failed($args)
    {
        if ($this->handoff) {
            header('Location: ' . $this->members . '/me?webmail=unavailable', true, 303);
            exit;
        }
        return $args;
    }

    private function remember($grant)
    {
        $_SESSION['moc_link'] = ['link' => $grant['link'], 'person_id' => $grant['person_id']];
    }

    public function unlink_session($args)
    {
        if (isset($_SESSION['moc_link'])) {
            $result = $this->front('logout', $_SESSION['moc_link']);
            $this->logout_failed = ($result['active'] ?? null) !== false;
        }
        return $args;
    }

    public function logout_after($args)
    {
        if ($this->logout_failed) {
            $this->stop(503, 'Signed out of webmail. Could not reach My account. Sign out there too.');
        }
        return $args;
    }

    private function expired($rc)
    {
        $rc->kill_session();
        // The background mail check expects a Roundcube command, never an
        // HTML login page. Send the same session-expired response as core.
        if ($rc->output->ajax_call || $rc->output->get_env('framed')) {
            $rc->output->command('session_error', $rc->url(['_err' => 'session']));
            $rc->output->send('iframe');
        }
        header('Location: /', true, 303);
        exit;
    }

    public function ready($args)
    {
        $rc = rcmail::get_instance();
        if (empty($_SESSION['user_id'])) {
            return $args;
        }

        if (!isset($_SESSION['moc_link'])) {
            // A session from before the upgrade has no matching member
            // sign-in. Require a fresh login instead of trusting it forever.
            if (!isset($_SESSION['moc_destination']) || !$rc->session->check_auth()) {
                $this->expired($rc);
            }
            // This identity is from authenticated IMAP, never a query field.
            $grant = $this->front('issue', ['address' => $rc->user->get_username()]);
            if (empty($grant['code']) || empty($grant['link']) || !isset($grant['person_id'])) {
                $rc->kill_session();
                $this->stop(503, 'Could not connect your account. Please sign in again.');
            }
            $this->remember($grant);
            $this->post_to_members($grant['code']);
        }

        $check = $this->front('check', $_SESSION['moc_link']);
        if (!isset($check['active'])) {
            $this->stop(503, 'Cannot check your sign-in right now. Try again shortly.');
        }
        if (!$check['active']) {
            $this->expired($rc);
        }

        if (isset($_SESSION['moc_destination']) && ($_GET['_moc'] ?? '') === 'continue') {
            $destination = $_SESSION['moc_destination'];
            unset($_SESSION['moc_destination'], $destination['abort'], $destination['_err'], $destination['_moc']);
            $rc->output->redirect($destination, 0, true);
        }
        return $args;
    }

    private function post_to_members($code)
    {
        $nonce = base64_encode(random_bytes(24));
        $action = htmlspecialchars($this->members . '/me/sso', ENT_QUOTES, 'UTF-8');
        $code = htmlspecialchars($code, ENT_QUOTES, 'UTF-8');
        header('Cache-Control: no-store');
        header('Referrer-Policy: origin');
        header("Content-Security-Policy: default-src 'none'; script-src 'nonce-$nonce'; "
            . "form-action {$this->members} 'self'; base-uri 'none'; frame-ancestors 'none'");
        header('Content-Type: text/html; charset=utf-8');
        echo '<!doctype html><html lang="en"><title>Signing in</title>'
            . '<meta name="viewport" content="width=device-width, initial-scale=1">'
            . '<form method="post" action="' . $action . '">'
            . '<input type="hidden" name="moc_code" value="' . $code . '">'
            . '<button type="submit">Continue to webmail</button></form>'
            . '<script nonce="' . $nonce . '">document.forms[0].submit()</script></html>';
        exit;
    }
}
