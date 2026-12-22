# Means of Correspondence for Roundcube

Compose mounts this directory read-only at `/var/www/html/skins/moc`. The
Roundcube configuration selects `moc` by default and builds the **My account**
link from the mail hostname. A saved skin preference takes precedence.

This skin extends [Elastic](https://github.com/roundcube/roundcubemail/tree/1.6.22/skins/elastic)
by Aleksander Machniak and the Roundcube Dev Team. The parent skin stays in
the upstream image under its [CC BY-SA 3.0 license](https://creativecommons.org/licenses/by-sa/3.0/).
The MoC additions use the project's MIT license.

The layout include loads Elastic first, then adds the stylesheet and masthead.
Roundcube still renders the login form, message views, editor, and plugin controls.
The poster and icons are local copies of the MoC site artwork so webmail can
load them without contacting another host.

When updating Roundcube, check the layout include, the message and settings
frames, the phone menu, and both color modes. Under **Settings → Preferences →
User Interface**, switch to Elastic and back to verify both choices still work.
