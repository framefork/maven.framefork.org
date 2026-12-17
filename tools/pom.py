"""Reads the few fields of a POM that the checks need, and refuses a POM that Maven could read in another way."""
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass

from refused import Refused, quoted

NAMESPACE = "{http://maven.apache.org/POM/4.0.0}"
FORBIDDEN = {
    "repositories": "would send the users of the library to other servers",
    "pluginRepositories": "would send the users of the library to other servers",
    "relocation": "would give the users of the library another artifact",
}


@dataclass(frozen=True)
class Pom:
    coordinates: str  # group:artifact:version
    packaging: str


class WithoutDoctype(ElementTree.TreeBuilder):
    """A DOCTYPE can declare entities, and a POM needs none. The parser calls this for every encoding, unlike a search in the bytes."""

    def doctype(self, name, public_id, system):
        raise Refused("a POM with a DOCTYPE")


def parse(content):
    try:
        project = ElementTree.fromstring(content, ElementTree.XMLParser(target=WithoutDoctype()))
    except (ElementTree.ParseError, LookupError, ValueError) as e:  # the last two: an encoding that Python does not know, or that its parser does not support
        raise Refused(f"not readable as XML: {quoted(e)}")
    if project.tag != f"{NAMESPACE}project" or not all(element.tag.startswith(NAMESPACE) for element in project.iter()):
        raise Refused("not a <project> with all elements in the namespace of Maven")
    for name, effect in FORBIDDEN.items():  # anywhere, for example also in a profile
        if project.find(f".//{NAMESPACE}{name}") is not None:
            raise Refused(f"the POM has <{name}>, which {effect}")

    def text(*path):
        element = project
        for name in path:
            found = element.findall(NAMESPACE + name)
            if len(found) > 1:
                raise Refused(f"the POM has more than one <{name}> in the same place")
            if not found:
                return ""
            element = found[0]
        return (element.text or "").strip()

    # Maven takes a missing groupId or version from the parent.
    coordinates = ":".join([text("groupId") or text("parent", "groupId"), text("artifactId"), text("version") or text("parent", "version")])
    return Pom(coordinates, text("packaging") or "jar")
