"""The FAQ entries a new hub starts with (also used by Admin -> FAQ -> Restore default questions).

Answers are Markdown. {HUB} is replaced by the hub's address when the page is shown.
"""



def faq_text(text):
    """Marks a default FAQ question or answer for translation (manage.py makepo). The FAQ page shows the
    translation while the stored text is still the default; edited entries are shown as written."""
    return text


DEFAULT_FAQ = [
    # ---------------------------------------------------------------- Getting started
    ("start", faq_text("What is this hub?"), faq_text("""
This hub is a private package server for **Python** and **Node.js** packages. Developers install packages from it
with `pip` and `npm`, and publish their own with `twine` and `npm publish`.

It works offline: it never connects to pypi.org or npmjs.com. It only serves packages that were uploaded or
imported by an administrator, together with their dependencies.
""")),
    ("start", faq_text("Do I need an account?"), faq_text("""
You can browse packages without an account unless the administrators require login for the whole site.

You need an account to **publish** packages, to post in the forum and to create API keys. Depending on the
hub's settings, installing packages may also need an API key (see *When do I need an API key to
install?*).

To sign up, use **Register** in the top bar and enter a **user ID**, your **name**, your **phone number** and a
password. The user ID is your identity on the hub: you log in with it and it is shown on your packages and posts.
It may contain only English letters and numbers (A-Z, a-z, 0-9) and can't be changed later.
If registration is closed, ask an administrator to create an account for you.
""")),
    ("start", faq_text("Where are the exact commands for my computer?"), faq_text("""
Open the [Getting started page]({HUB}/docs/). Its **Set up your computer** section has ready-to-paste commands for
Windows (PowerShell) and Linux (bash), filled in with this hub's address. When an API key is required, the
commands include `<API_KEY>`; replace it with your own API key.
""")),
    # ---------------------------------------------------------------- Installing
    ("install", faq_text("How do I install a Python package with pip?"), faq_text("""
Point pip at the hub's index:

```
pip install --index-url {HUB}/python/pypi/simple/ PACKAGE
```

To use the hub for every install, save it once:

```
pip config set global.index-url {HUB}/python/pypi/simple/
```

Don't add `extra-index-url` for pypi.org: this network can't reach it. If the hub uses plain `http://` (not
`https://`), also run `pip config set global.trusted-host` with the hub's host name.
""")),
    ("install", faq_text("How do I install a Node package with npm?"), faq_text("""
Point npm at the hub's registry once, then install as usual:

```
npm config set registry {HUB}/node/npm/
npm install PACKAGE
```

Yarn, pnpm and Bun read the same `.npmrc` settings, if the administrators allow them.
""")),
    ("install", faq_text("When do I need an API key to install?"), faq_text("""
When the administrators turn on *Require API key to install*, when the hub requires login for downloads, and for
**private** repositories. The [Getting started page]({HUB}/docs/) says whether a key is needed and shows the
commands with it:

```
pip install --index-url http://__token__:<API_KEY>@HOST/python/pypi/simple/ PACKAGE
npm config set "//HOST/node/npm/:_authToken=<API_KEY>"
```

An API key with the *read* scope is enough to install. Logging in with a browser does not count as an API key.
""")),
    ("install", faq_text("pip says \"No matching distribution found\" or npm returns 404"), faq_text("""
The hub only has packages that were imported into it. Check that:

- the package name is spelled correctly (search for it on this site);
- the version you asked for exists on its package page;
- for Python, a wheel exists for your Python version and operating system, or a source distribution is
  available.

If the package or one of its dependencies is missing, ask an administrator to import it, for example in the
**Help & support** forum category.
""")),
    ("install", faq_text("Why can't I download package files from my browser?"), faq_text("""
The administrators can allow downloads only through package managers, to stop scripts from copying the whole hub.
Then package pages have no Download button, and browsers, curl and scripts get *403 Downloads are only available
through package managers*. Install with pip or npm instead.
""")),
    # ---------------------------------------------------------------- Publishing
    ("publish", faq_text("How do I upload a Python package?"), faq_text("""
1. Create an API key with the **publish** scope under **Account → API keys**.
2. Save this as `~/.pypirc` (`%USERPROFILE%\\.pypirc` on Windows):

```
[distutils]
index-servers = hub

[hub]
repository = {HUB}/python/pypi/legacy/
username = __token__
password = <API_KEY>
```

3. Build and upload:

```
python -m build
twine upload --repository hub dist/*
```

You can also upload `.whl`, `.tar.gz` or `.zip` files from this site: **All packages → Upload**.
""")),
    ("publish", faq_text("How do I publish a Node package?"), faq_text("""
Add your API key to `.npmrc` and publish:

```
npm config set "//HOST/node/npm/:_authToken=<API_KEY>"
npm publish --registry {HUB}/node/npm/
```

Or log in with your hub password, which creates a publish API key for you:

```
npm login --auth-type=legacy --registry {HUB}/node/npm/
```
""")),
    ("publish", faq_text("How do I upload Node packages I already installed (node_modules)?"), faq_text("""
Open **Upload**, choose an **npm** repository, and under *Or installed npm packages* choose the `node_modules`
folder. Your browser packs every package in it (nested and scoped ones too) like `npm pack` and uploads them
one by one. No command line or API key is needed.

Packages that are already on the hub are shown as *already on the hub*, so uploading the same folder again is
harmless. A version of a package that someone else owns (for example an older `cookie` your project needs) is
kept as *waiting for approval* until an administrator approves it. npm only installs the builds for its own platform: a folder from a Windows x64 computer has the
Windows x64 builds of packages like `esbuild`, so upload a folder from each platform your users need.
""")),
    ("publish", faq_text("Why is my upload \"waiting for approval\"?"), faq_text("""
The administrators can require approval for uploads, for new packages only or for every new version. A waiting
upload is visible to you on its package page, but pip, npm and other users can't see it until an administrator
approves it. If it is rejected, it is deleted and you can upload a corrected version.
""")),
    ("publish", faq_text("Why was my package or file renamed?"), faq_text("""
Some names are invalid: npm names with capital letters or spaces, or Python files whose name doesn't match the
metadata inside them (for example `annotated_doc.whl`). The hub stores them under a corrected name, such as
`annotated_doc-0.0.4-py3-none-any.whl`, so that pip and npm can find them. The original name is kept on the package
page, and npm requests for the old name still work.
""")),
    ("publish", faq_text("Upload fails with \"File already exists\" or \"cannot publish over\""), faq_text("""
Each version can be published only once, even after it is deleted. Increase the version number in
`pyproject.toml` or `package.json` and upload again.
""")),
    ("publish", faq_text("Who can publish new versions of my package?"), faq_text("""
The first person to publish a package name becomes its **owner**. Owners add maintainers on the package's
**Manage** page; maintainers can publish new versions too. Upload errors such as *403 not a maintainer* mean
someone else owns the name: ask the owner to add you.

On the site's **Upload** page a new version of someone else's package is not refused: it waits for an
administrator's approval, and npm and pip can't see it until it is approved.
""")),
    # ---------------------------------------------------------------- Accounts
    ("account", faq_text("How do I create an API key?"), faq_text("""
Open **Account → API keys**, give the key a name, and choose:

- **Scope**: *read* to install packages, *publish* to upload them;
- **Repository**: all repositories, or just one;
- **Expiration**: how long the key works.

The key is shown **only once**: copy it right away and keep it out of version control. If it leaks, revoke it
on the same page and create a new one.
""")),
    ("account", faq_text("I forgot my password"), faq_text("""
Ask an administrator to reset it: they can set a new password from your account page in the admin console.
After logging in, change it to one only you know under **Security** on your profile.
""")),
    ("account", faq_text("How do I change my profile picture?"), faq_text("""
Open your profile page (your name in the top bar) and use **Profile picture**. PNG, JPEG, GIF and WebP pictures up
to 5 MB are accepted; they are cropped to a square. **Remove picture** goes back to the default picture.
""")),
    # ---------------------------------------------------------------- Blocks
    ("access", faq_text("My account is suspended. What does that mean?"), faq_text("""
An administrator suspended your account, usually with a reason shown on the login page. While suspended you
can't log in, and your API keys may have been revoked, so pip and npm stop working with them. Contact the
administrators to have the account reinstated; revoked API keys must be created again afterwards.
""")),
    ("access", faq_text("pip or npm says \"Downloads have been disabled for your account\""), faq_text("""
An administrator blocked downloads for your account. Other messages point to other blocks:

- *Downloads of 'NAME' are blocked*: that one package is blocked, often with a reason;
- *Downloads from repository 'NAME' are disabled*: the whole repository is switched off;
- *Downloads from your IP address have been blocked*: your computer's address is blocked.

Contact the administrators if you think a block is a mistake.
""")),
    ("access", faq_text("Upload fails with \"Uploads have been disabled for your account\""), faq_text("""
An administrator blocked publishing for your account. You can still install packages. Contact the
administrators to have uploads allowed again.
""")),
    ("access", faq_text("Why was my IP address blocked?"), faq_text("""
The hub watches download traffic. An address that downloads very many files or packages in a short time can be
flagged and, if the administrators turned on automatic blocking, blocked for a while (24 hours by default). A whole
office behind one shared address can trigger this during large CI runs. Ask the administrators to lift the block
or raise the limits.
""")),
    ("access", faq_text("\"Too many failed login attempts\""), faq_text("""
After several wrong passwords from the same address, logins from it are paused for 15 minutes. Wait and try
again, or reset your password.
""")),
    # ---------------------------------------------------------------- Forum
    ("forum", faq_text("Where can I ask for help or request a missing package?"), faq_text("""
Use the [forum]({HUB}/forum/): **Help & support** for problems installing or publishing, **Python packages** and
**Node packages** for packaging questions. Mention the exact package name and version you need, and the error
message you see. Posts support Markdown, and the editor has a Preview tab.
""")),
]
