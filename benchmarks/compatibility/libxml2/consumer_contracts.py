"""Build one lxml source against pinned libxml2 versions and observe three boundaries."""

from argparse import ArgumentParser
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

LIBXML2 = {
    "2.13.8": "eb0a2f2b91566384f378d870ffcd69c0a24162cc",
    "2.14.6": "d23960a130c5bb82779c9405fbbf85e65fb3c57c",
    "2.15.0": "0bea77c8289324483c0504d36ac730bb03f6a70b",
}
LIBXSLT = "71be7a32637760d769b193d95e0c745ecb86b679"
LXML = "283d02ec8966c0e99f4666dc7bdd936479e97246"

PROBE = r"""
from lxml import etree
from pathlib import Path
import gzip
import json
import sys

version = tuple(map(int, sys.argv[1].split(".")))
assert etree.LIBXML_VERSION == etree.LIBXML_COMPILED_VERSION == version, (
    etree.LIBXML_VERSION, etree.LIBXML_COMPILED_VERSION, etree.__file__,
)
assert 'zlib' in etree.LIBXML_FEATURES, etree.LIBXML_FEATURES

html = etree.fromstring(
    b"<html><body><div><p>Some text<i>\r\n</i></p></div>\r\n</body></html>",
    etree.HTMLParser(no_network=True),
)
div = html.find(".//div")
normal = {
    "tail": div.tail,
    "inner_text": div.find(".//i").text,
    "with_tail": etree.tostring(div, method="html", with_tail=True).decode(),
    "without_tail": etree.tostring(div, method="html", with_tail=False).decode(),
}

def xml_error(exc):
    error = exc.error_log.last_error
    return {"class": type(exc).__name__, "category": error.type_name, "message": error.message}

try:
    etree.XML(b"<root><item>local</item></root>").xpath("//unknown:item")
except etree.XPathError as exc:
    xpath = xml_error(exc)
else:
    raise ValueError("XPath with an undefined prefix succeeded")

xml = b"<page><title>Native</title></page>"
Path("fixture.xml").write_bytes(xml)
Path("fixture.xml.gz").write_bytes(gzip.compress(xml, mtime=0))
opened = {}
for file in ("fixture.xml", "fixture.xml.gz"):
    opened[file] = {}
    for decompress in (False, True):
        parser = etree.XMLParser(decompress=decompress, no_network=True, resolve_entities=False)
        try:
            document = etree.parse(file, parser)
        except etree.XMLSyntaxError as exc:
            opened[file][str(decompress).lower()] = xml_error(exc)
        else:
            opened[file][str(decompress).lower()] = {"title": document.findtext("title")}

encoded = Path("written.html.gz").read_bytes()
markup = gzip.decompress(encoded)
document = etree.fromstring(markup, etree.HTMLParser(no_network=True))
print(json.dumps({
    "libxml": etree.LIBXML_VERSION,
    "libxslt": etree.LIBXSLT_VERSION,
    "html": normal, "xpath": xpath, "input": opened,
    "gzip_output": {"format": encoded[:3].hex(),
                    "html": markup.decode(), "title": document.findtext(".//title")},
}))
"""

R_SERIALIZER_PATH = r"""
#include <libxml/HTMLparser.h>
#include <libxml/xmlsave.h>
#include <zlib.h>

static int write_chunk(void *output, const char *bytes, int length) {
    return gzwrite(output, bytes, length);
}

int main(void) {
    const char input[] = "<html><title>Foo</title></html>";
    int options = HTML_PARSE_RECOVER | HTML_PARSE_NOERROR | HTML_PARSE_NOBLANKS |
                  HTML_PARSE_NONET | XML_PARSE_HUGE;
    htmlDocPtr doc = htmlReadMemory(input, sizeof input - 1, NULL, NULL, options);
    if (doc == NULL) return 1;
    gzFile file = gzopen("written.html.gz", "wb");
    if (file == NULL) return 2;
    xmlSaveCtxtPtr save = xmlSaveToIO(write_chunk, NULL, file, "UTF-8", XML_SAVE_FORMAT);
    if (save == NULL) return 3;
    long stored = xmlSaveDoc(save, doc);
    int closed = xmlSaveClose(save);
    int compressed = gzclose(file);
    xmlFreeDoc(doc);
    return stored < 0 || closed < 0 || compressed != Z_OK;
}
"""


def command(*args, cwd=None, env=None, data=None):
    return subprocess.run(args, cwd=cwd, env=env, input=data, capture_output=True,
                          timeout=360, check=True).stdout


def archive(repo, revision, destination):
    destination.mkdir()
    command("tar", "-xf", "-", "-C", destination,
            data=command("git", "archive", revision, cwd=repo))


def install(source, prefix, options):
    build = source / "build"
    command("cmake", "-S", source, "-B", build, "-DCMAKE_BUILD_TYPE=Release",
            f"-DCMAKE_INSTALL_PREFIX={prefix}", f"-DCMAKE_INSTALL_RPATH={prefix / 'lib'}",
            "-DCMAKE_C_COMPILER=clang", "-DCMAKE_INSTALL_LIBDIR=lib", *options)
    command("cmake", "--build", build, "--parallel", "2")
    command("cmake", "--install", build)


def observe(workspace, checkouts, version, commit):
    folders = {name: workspace / name for name in ("libxml2", "libxslt", "lxml")}
    for name, selected in (("libxml2", commit), ("libxslt", LIBXSLT), ("lxml", LXML)):
        archive(checkouts / name, selected, folders[name])
    prefix = workspace / "installed"
    install(folders["libxml2"], prefix, (
        "-DLIBXML2_WITH_TESTS=OFF", "-DLIBXML2_WITH_PROGRAMS=OFF",
        "-DLIBXML2_WITH_PYTHON=OFF", "-DLIBXML2_WITH_ZLIB=ON",
        "-DLIBXML2_WITH_LEGACY=ON", "-DLIBXML2_WITH_HTTP=OFF",
    ))
    install(folders["libxslt"], prefix, (
        f"-DCMAKE_PREFIX_PATH={prefix}",
        "-DLIBXSLT_WITH_TESTS=OFF", "-DLIBXSLT_WITH_PROGRAMS=OFF",
        "-DLIBXSLT_WITH_PYTHON=OFF",
    ))
    runtime = f"-Wl,-rpath,{prefix / 'lib'}"
    environment = {**os.environ, "CC": "clang", "CFLAGS": "-O1", "LDFLAGS": runtime,
                   "XML2_CONFIG": str(prefix / "bin/xml2-config"),
                   "XSLT_CONFIG": str(prefix / "bin/xslt-config"),
                   "PYTHONPATH": str(folders["lxml"] / "src")}
    command(sys.executable, "setup.py", "build_ext", "--with-cython", "--inplace",
            cwd=folders["lxml"], env=environment)
    native = workspace / "write.c"
    native.write_text(R_SERIALIZER_PATH)
    command("clang", "-Wno-deprecated-declarations", "-I", prefix / "include/libxml2",
            "-L", prefix / "lib", runtime, native, "-lxml2", "-lz", "-o", "write", cwd=workspace)
    command(workspace / "write", cwd=workspace)
    return json.loads(command(sys.executable, "-c", PROBE, version, cwd=workspace, env=environment))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("checkouts", type=Path, help="Containing libxml2, libxslt and lxml repositories.")
    parser.add_argument("--version", choices=LIBXML2, action="append")
    args = parser.parse_args()
    try:
        with TemporaryDirectory(prefix="mizume-libxml2-") as temporary:
            observations = {}
            for version in args.version or LIBXML2:
                workspace = Path(temporary) / version
                workspace.mkdir()
                observations[version] = observe(workspace, args.checkouts.resolve(), version, LIBXML2[version])
    except subprocess.CalledProcessError as error:
        print(error.stdout.decode(errors="replace")[-2000:], file=sys.stderr)
        print(error.stderr.decode(errors="replace")[-4000:], file=sys.stderr)
        raise
    print(json.dumps({"libxml2": LIBXML2, "libxslt": LIBXSLT, "lxml": LXML,
                      "observations": observations}, indent=2))


if __name__ == "__main__":
    main()
