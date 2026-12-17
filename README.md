# maven.framefork.org

This repository publishes [framefork](https://github.com/framefork)'s own libraries to the Maven repository [maven.framefork.org](https://maven.framefork.org). A library builds, signs and releases its files in its own repository. From here, the released files are copied to the public address.

**To use a library,** open its page on [maven.framefork.org](https://maven.framefork.org). If something does not work, open an issue in the repository of that library. Other projects cannot be published here.

The rest of this page is for maintainers.

## How a version gets published

1. The release workflow of the library attaches `maven-repository.zip` to a GitHub release. The zip holds all files of the version, with signatures and checksums.
2. A pull request here adds a **record** of that release, `releases/<library>/<version>.json`. The record has the SHA-256 of the zip, and the size and MD5 of every file in it.
3. The merge starts the workflow [Sync](.github/workflows/sync.yml). It uploads the files to a Cloudflare R2 bucket, which `maven.framefork.org` serves.

There are no jars in this repository. The zip on the GitHub release is the original. The records say what was published, so a replaced or deleted zip is noticed.

The index files `maven-metadata.xml` and the pages are generated from the records and from [`libraries.toml`](libraries.toml).

## Publish a version

The last job of the library's release workflow opens the pull request, as a draft. Look at "Files changed": it has to show exactly one new file below `releases/`. Publish only a release that you started yourself. Then mark the pull request as ready and merge it.

If that job failed, the release itself is complete. Read its message, and choose "Re-run failed jobs" in the run of the library. If that does not help, open the pull request yourself with the command below.

### Open the pull request yourself

This is for repairs, and for several versions at once. You need [`gh`](https://cli.github.com) with a login, Python 3.12 or newer, GnuPG, and a clean checkout of the newest `main`.

```bash
python3 tools/new_release.py --open framefork-gradle-plugins 0.8.0
```

The command checks the release completely, commits the record on a new branch and opens the pull request. Without `--open` it only prints the last two commands. You can name several versions.

If the push is refused because the branch exists already, a failed job has left it behind. Check that it has no open pull request, delete the branch on GitHub and in your clone, and run `new_release.py` again.

### Merge it

The check `Check` derives the record again from GitHub and compares it with the one in the pull request. The artifact `pages` of that run holds the pages as they will look.

**Merging publishes the version for good.** Nobody can replace or remove it afterwards. A mistake needs a new version. Merge soon after the pull request is open: whoever can push to its branch can change it until then.

After the merge, look at the run of `Sync`:

```bash
gh run list --repo framefork/maven.framefork.org --workflow sync.yml --limit 3
```

### If the run is red

Every run compares the whole bucket with the records and uploads what is missing. So it is always safe to start one:

```bash
gh workflow run sync.yml --repo framefork/maven.framefork.org
```

Look for the message in the log:

- **`cannot list the bucket`:** the upload key has expired or is not right. [Renew it](#renew-the-upload-key). If the message says that the answer is not a listing, check the secret `R2_ENDPOINT` first.
- **`<library> <version> is not published`:** the message gives the reason. All other versions are published. Correct the cause, then start a run.
- **`somebody else has written to the bucket`:** nothing was uploaded. Find out who wrote there before you do anything else. If it was not you, renew the upload key. Then remove the unknown file in the Cloudflare dashboard.
- **`no lock rule protects it`:** the files are public, but the upload key could overwrite them. [Run the settings script](#change-the-bucket-or-the-domain).
- **Any other message of the step "Upload":** start a run. It continues where the last one stopped.
- **The job "Verify the public repository" failed:** the files are in the bucket. But the public address does not deliver them as it should, or a build with them fails. Choose "Re-run failed jobs" in this run. Do not start a new run instead: the build runs only for new versions, so a new run would skip it. If it fails again, look for a changed setting of the zone.

## Withdraw a version

A published version cannot be removed, but you can stop offering it. Publish a corrected version first. Then add the bad one to its library in `libraries.toml`, above `[library.artifacts]`:

```toml
withdrawn = { "0.8.0" = "Breaks the build on Windows. Use 0.8.1." }
```

After the merge, version ranges and update bots no longer find the version. The page still lists it, with the reason. Its files stay, so builds that use it go on working.

The pull request check refuses to withdraw the last version that still has the settings plugin. It also refuses to change or remove a record. **There is no prepared way to remove the files of a version,** for example because they contain a secret. Treat such a secret as public and replace it.

## If a release on GitHub is lost

The workflow [Status](.github/workflows/status.yml) compares the records with GitHub every Monday. It turns red if a release was deleted, if its zip was replaced, or if it is not immutable. GitHub then sends a mail to the person who last changed the schedule of the workflow.

A deleted release cannot come back, because GitHub never accepts its version number again. The bucket then has the only copy of the files:

1. Save the files. This command needs `jq`, and uses `framefork-gradle-plugins` `0.8.0` as the example:

   ```bash
   jq -r '.files | keys[]' releases/framefork-gradle-plugins/0.8.0.json |
     while read -r file; do curl -fsS --create-dirs -o "saved/$file" "https://maven.framefork.org/$file" || break; done
   ```

2. Keep the directory `saved` outside of GitHub and Cloudflare.
3. Add the version to its library in `libraries.toml`, next to `default_branch`: `known_lost_releases = ["0.8.0"]`.

From then on, the report names the loss as a warning and is green again.

**GitHub stops the weekly report after 60 days without activity in this repository.** This command starts it again:

```bash
gh workflow enable status.yml --repo framefork/maven.framefork.org
```

## Rebuild the bucket

If files are missing in the bucket, or all of them, start a run of `Sync`. It downloads the zips from GitHub, checks them again and uploads everything that is missing.

- A version whose release is lost cannot be rebuilt this way, and the run stays red. Upload the saved files by hand, then it is green again.
- The files get a new date. Update bots can then take old versions for new ones.

If the bucket itself is gone, [run the settings script](#change-the-bucket-or-the-domain) first. Then [renew the upload key](#renew-the-upload-key), because it belongs to the old bucket.

## Add a library or an artifact

A library has to release with the [shared workflow](https://github.com/framefork/framefork-gradle-plugins/blob/main/RELEASING.md#releasing-the-other-framefork-repositories) of framefork-gradle-plugins, and needs immutable releases switched on.

**The name of a library is the name of its repository on GitHub.** The tools take it from there, for the directory of its records, the address of its page and the commands. The name needs lower-case letters, digits and hyphens only.

1. Add a `[[library]]` to `libraries.toml`, or the new artifact to `[library.artifacts]`. The comments in the file explain each field. This command prints `repository_id`:

   ```bash
   gh api repos/framefork/framefork-gradle-plugins --jq .id
   ```

2. If the library signs with another key, add the public key as `keys/<fingerprint>.asc`.
3. Merge the pull request.
4. [Run the settings script](#change-the-bucket-or-the-domain). It makes the lock rules of the new artifacts.
5. Only then publish the first version.

**Do not skip step 4.** Without lock rules, the upload key can overwrite and delete the new files.

Each artifact needs ten lock rules, one for each first digit of a version. A bucket can have at most 1,000 rules, so there is room for 100 artifacts.

The pages can describe only settings plugins for Gradle so far. The first library of another kind needs a template of its own.

## Change the bucket or the domain

[`tools/cloudflare_settings.py`](tools/cloudflare_settings.py) sets up the bucket, its lock rules, the domain and the rules of the zone. It runs only on your machine. It never removes a rule that somebody else made.

1. Create an **account** token in the Cloudflare dashboard, with a short expiry: Manage account > Account API tokens. It needs these permissions:
   - for the account: Workers R2 Storage: Edit
   - for the domain `framefork.org`: Zone: Read, DNS: Edit, Bot Management: Edit, Single Redirect: Edit, Transform Rules: Edit, Config Rules: Edit, Cache Rules: Edit
2. Write it to `~/.config/framefork-maven/cloudflare.env`. The file needs the mode 600 and these two lines:

   ```properties
   CF_ACCOUNT_ID=<account id>
   CF_ADMIN_TOKEN=<token>
   ```

3. Run the script. It only shows what it would change:

   ```bash
   python3 tools/cloudflare_settings.py framefork.org maven-framefork-org
   ```

4. If the changes are what you expect, run it again with `--write`.
5. Delete the token in the dashboard.

Never put the account id or the login address into this repository, a pull request or a log.

## Renew the upload key

The key is an R2 API token with an expiry date, and Cloudflare may not remind you. Put the date into your calendar.

1. In the Cloudflare dashboard, open R2 > Overview > API Tokens > Manage, and create an **account** API token.
2. Give it "Object Read & Write" for the bucket `maven-framefork-org` only.
3. Store both parts. Each command asks for the value, so that it gets into no file and no shell history:

   ```bash
   gh secret set R2_ACCESS_KEY_ID --env r2 --repo framefork/maven.framefork.org
   gh secret set R2_SECRET_ACCESS_KEY --env r2 --repo framefork/maven.framefork.org
   ```

4. Start a run of `Sync`. If it is green, delete the old token.

The environment `r2` also has the secret `R2_ENDPOINT`, because the address contains the account id, and the variable `R2_BUCKET`.

## What protects what

- **Published files:** the lock rules of the bucket. The upload key can neither change them nor overwrite or delete a locked file. An administrator of the Cloudflare account can.
- **The merge:** only an administrator of this repository can merge. The GitHub App `release-maven-framefork-org`, which opens the pull requests of the release workflows, cannot.
- **The upload key:** only the branch `main` can use the environment `r2`, and only two steps of `Sync` get the key.
- **What gets published:** the checks of the zip. They cover its origin, its signatures, its paths and its contents. `Sync` repeats them before an upload.
- **People who use the libraries:** the signatures. framefork-gradle-plugins describes [how Gradle checks them](https://github.com/framefork/framefork-gradle-plugins#accept-only-plugins-signed-by-framefork).

**A green check proves nothing for a pull request that changes the tools, the workflows or `libraries.toml`.** It runs the pull request's own version of them. Read such a pull request before you merge it. Its code then runs on `main`, next to the upload key. For the same reason, a pull request has either records or other files, never both.

## Work on the tools

The tools need only Python and its standard library, `gh`, `git` and GnuPG. The tests reach neither GitHub nor Cloudflare:

```bash
python3 -m unittest discover --start-directory tests
```

Some tests of the sync need the AWS CLI, and are skipped without it.

- After a wanted change of the pages, `python3 tests/test_pages.py --write` writes the expected pages again.
- [`tests/gradle_build.py`](tests/gradle_build.py) runs a real Gradle build against a local copy of the repository. It needs the internet, so you start it by hand.
- [`tests/howto_build.py`](tests/howto_build.py) does the same for the instructions of the start page, with Gradle and Maven. Run it after a change of them.
- If `icons/framefork.png` changes, [`icons/make.py`](icons/make.py) makes the icons of the pages from it. Commit the results.
- `tests/pack.py` is a copy from framefork-gradle-plugins. If it changes there, copy it.

## License

[Apache License 2.0](LICENSE)
