"""Makes everything in the Maven repository that does not come from a release: maven-metadata.xml for each artifact, and the pages for people with
their icons.

pages.py DIRECTORY writes them there. Only libraries.toml, the records, the templates and the icons are read, so the same records always give the same bytes."""
import hashlib
import sys
from html import escape
from pathlib import Path
from string import Template

import configuration
import records
from configuration import version_key
from refused import Refused

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
ICONS = Path(__file__).resolve().parent.parent / "icons"
# At the root of the Maven repository, where browsers look for them even without a link. Once published, a name has to stay here: the sync never deletes a file,
# and stops if the bucket has one that it does not know.
ICON_NAMES = ("apple-touch-icon.png", "favicon.ico")
LIBRARY_ROW = '<tr><td><a href="/$name/">$title</a><br/>$summary</td><td><code>$version</code></td><td class="date">$date</td></tr>\n'
VERSION_ROW = '<tr><td><code>$version</code></td><td class="date">$date</td><td><a href="https://github.com/$repository/releases/tag/$tag" aria-label="Release notes of $version">Release notes</a>$note</td></tr>\n'
ARTIFACT_ROW = '<tr><td><code>$name</code><br/>$description$note</td><td><a href="/$artifact/maven-metadata.xml" aria-label="metadata of $name">metadata</a></td></tr>\n'


class Html(str):
    """Text that is HTML already. Everything else is escaped."""


def render(template, **values):
    return Html(Template(template).substitute({name: value if isinstance(value, Html) else escape(value) for name, value in values.items()}))


def page(title, summary, template, **values):
    body = render((TEMPLATES / template).read_text(encoding="utf-8"), title=title, summary=summary, **values)
    return render((TEMPLATES / "page.html").read_text(encoding="utf-8"), title=title, summary=summary, body=body).encode()


def build(settings, known):
    """{path: content}. known: the records of all releases whose files are in the Maven repository. Nothing here mentions any other version."""
    output, rows, signatures = {}, [], []
    for library in settings.libraries:
        releases = sorted((record for record in known if record["library"] == library.name), key=lambda record: version_key(record["version"]), reverse=True)
        if not releases:
            continue
        offered = [release for release in releases if release["version"] not in library.withdrawn]
        for artifact in library.artifacts:
            if having := containing(artifact, releases):
                content = metadata(artifact, having, containing(artifact, offered))
                output[f"{artifact}/maven-metadata.xml"] = content
                # Maven asks for the .sha1, and for no other checksum if it is there. Gradle asks for none when it has no older copy.
                output[f"{artifact}/maven-metadata.xml.sha1"] = hashlib.sha1(content).hexdigest().encode()
        usable = containing(library.settings_artifact, offered)
        if not usable:  # only for a moment: the others are there, but their files are not in the bucket yet
            continue
        output[f"{library.name}/index.html"] = library_page(library, releases, offered, recommended(usable))
        newest = recommended(usable)
        rows.append(render(LIBRARY_ROW, name=library.name, title=library.title, summary=library.summary, version=newest["version"], date=date(newest)))
        signatures.append(render((TEMPLATES / "root_signatures.html").read_text(encoding="utf-8"), name=library.name, title=library.title, settings_plugin=library.settings_plugin,
                                 repository=library.repository, default_branch=library.default_branch, fingerprint=fingerprint(library)))
    output["index.html"] = page("framefork Maven repository", "Releases of framefork's own projects.", "root.html", signatures=Html("".join(signatures)),
                                libraries=Html("".join(rows) or '<tr><td colspan="3">Nothing is published yet.</td></tr>\n'))
    return output | {name: (ICONS / name).read_bytes() for name in ICON_NAMES}


def containing(artifact, releases):
    return [release for release in releases if any(path.startswith(f"{artifact}/{release['version']}/") for path in release["files"])]


def recommended(releases):
    """The newest version, but no alpha, beta, milestone or release candidate as long as there is any other."""
    return next((release for release in releases if "-" not in release["version"]), releases[0])


def fingerprint(library):
    return " ".join(library.signing_key[i:i + 4] for i in range(0, 40, 4))


def date(release):
    return release["published_at"][:10]


def metadata(artifact, releases, offered):
    """The index that Gradle, Maven, Renovate and Dependabot read. It lists only the versions that are not withdrawn, so latest and release are the highest of
    those, and are missing if there is none. lastUpdated counts the withdrawn ones too: it must never go back, or a client could take its older copy for newer."""
    group, _, name = artifact.rpartition("/")
    updated = "".join(filter(str.isdigit, max(release["published_at"] for release in releases)))
    versions = "".join(f"      <version>{release['version']}</version>\n" for release in reversed(offered))
    newest = f"    <latest>{offered[0]['version']}</latest>\n    <release>{offered[0]['version']}</release>\n" if offered else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<metadata>
  <groupId>{group.replace('/', '.')}</groupId>
  <artifactId>{name}</artifactId>
  <versioning>
{newest}    <versions>
{versions}    </versions>
    <lastUpdated>{updated}</lastUpdated>
  </versioning>
</metadata>
""".encode()


def library_page(library, releases, offered, setup):
    """setup: the release for the setup block. It is the newest one with the settings plugin, which need not be the newest of the library."""
    newest = recommended(offered)
    artifacts = []
    for artifact, description in library.artifacts.items():
        if containing(artifact, releases):
            having = containing(artifact, offered)
            note = "" if newest in having else f" Last published in {having[0]['version']}." if having else " Every version of it is withdrawn."
            artifacts.append(render(ARTIFACT_ROW, artifact=artifact, name=artifact.rpartition("/")[2].removesuffix(".gradle.plugin"), description=description, note=note))
    return page(
        library.title, library.summary, "library.html", repository=library.repository, default_branch=library.default_branch, settings_plugin=library.settings_plugin,
        version=setup["version"], fingerprint=fingerprint(library), artifacts=Html("".join(artifacts)),
        versions=Html("".join(render(VERSION_ROW, version=release["version"], date=date(release), repository=library.repository, tag=release["tag"],
                                        note=f". Withdrawn: {library.withdrawn[release['version']]}" if release["version"] in library.withdrawn else "") for release in releases)))


def main(directory, root="."):
    settings = configuration.load(root)
    output = build(settings, records.load_all(root, settings))
    for path, content in output.items():
        file = Path(directory) / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
    print(f"{len(output)} files")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Refused as e:
        sys.exit(f"::error::{e}")
