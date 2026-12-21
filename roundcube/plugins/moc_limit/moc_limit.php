<?php

/**
 * Counts every webmail sign-in for the client address, at the front
 * (10 in 15 minutes). Roundcube's own limit counts per account only, and
 * only for accounts that have signed in before.
 *
 * If the front cannot be reached or does not answer 2xx, the sign-in is
 * refused.
 */
class moc_limit extends rcube_plugin
{
    public $task = 'login';

    private const CHECK_URL = 'http://10.213.71.3:8000/internal/webmail-login-check';
    private const MESSAGE_LIMITED = 'Too many sign-in attempts. Try again in a few minutes.';
    private const MESSAGE_UNAVAILABLE = 'Sign-in is unavailable right now. Try again in a few minutes.';

    private const NAME_URL = 'http://10.213.71.3:8000/internal/webmail-name';

    public function init()
    {
        $this->add_hook('authenticate', [$this, 'authenticate']);
        $this->add_hook('user_create', [$this, 'user_create']);
    }

    /**
     * On a person's first webmail sign-in, gives their first sending identity
     * the name the host typed on the setup page. Without it, their mail goes
     * out with only an address. Any failure leaves the name empty and lets the
     * sign-in go on.
     */
    public function user_create($args)
    {
        if (!empty($args['user_name']) || empty($args['user_email'])) {
            return $args;
        }

        $context = stream_context_create([
            'http' => [
                'method' => 'POST',
                'header' => "Content-Type: application/x-www-form-urlencoded\r\n",
                'content' => http_build_query(['address' => $args['user_email']]),
                'timeout' => 3,
                'ignore_errors' => true,
            ],
        ]);

        $body = @file_get_contents(self::NAME_URL, false, $context);
        if ($body !== false && !empty($http_response_header[0])
            && preg_match('#^HTTP/\S+\s+200\b#', $http_response_header[0])) {
            $name = trim(preg_replace('/[\x00-\x1F\x7F]/u', '', $body));
            if ($name !== '') {
                $args['user_name'] = $name;
            }
        }

        return $args;
    }

    public function authenticate($args)
    {
        // A request without a valid token cannot try a password.
        if (empty($args['valid'])) {
            return $args;
        }

        $context = stream_context_create([
            'http' => [
                'method' => 'POST',
                'header' => "Content-Type: application/x-www-form-urlencoded\r\n",
                'content' => http_build_query(['client' => rcube_utils::remote_addr()]),
                'timeout' => 3,
                'ignore_errors' => true,
            ],
        ]);

        $body = @file_get_contents(self::CHECK_URL, false, $context);
        $status = 0;
        if ($body !== false && !empty($http_response_header[0])
            && preg_match('#^HTTP/\S+\s+(\d{3})#', $http_response_header[0], $m)) {
            $status = (int) $m[1];
        }

        if ($status >= 200 && $status <= 299) {
            return $args;
        }

        // 429 means the client is over the limit. Anything else (the front
        // down, a timeout, an unexpected answer) also refuses the sign-in.
        $args['abort'] = true;
        $args['error'] = $status === 429 ? self::MESSAGE_LIMITED : self::MESSAGE_UNAVAILABLE;

        return $args;
    }
}
