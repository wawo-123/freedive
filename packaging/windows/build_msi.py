"""Build an MSI from the staged runtime. WiX 3 is supplied by the builder."""
from __future__ import annotations

from pathlib import Path
import hashlib
import subprocess
import uuid
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "build"
PAYLOAD = BUILD / "payload"
DIST = ROOT / "dist"
WIX = BUILD / "wix"
VERSION = "0.2.1"
UPGRADE = "D0EF76B4-511D-4F03-9B90-79D21AA3E5A8"
NS = "http://schemas.microsoft.com/wix/2006/wi"


def guid(key):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/wawo-123/freefall-win#" + key)).upper()


def stable_id(prefix, key):
    return prefix + "_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def add(parent, tag, **attrs):
    return ET.SubElement(parent, "{" + NS + "}" + tag, attrs)


def build():
    if not (PAYLOAD / "Freedive.exe").is_file():
        raise SystemExit("Run packaging/windows/stage.py first")
    WIX.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(exist_ok=True)
    root = ET.Element("Wix", xmlns=NS)
    product = add(root, "Product", Id="*", Name="Freedive for Windows", Language="2052",
                  Codepage="936", Version=VERSION, Manufacturer="wawo-123",
                  UpgradeCode=UPGRADE)
    add(product, "Package", InstallerVersion="500", Compressed="yes", InstallScope="perUser",
        Platform="x64", Description="Freedive for Windows (freedive-win) - voice control with visible progress",
        Comments="AGPL-3.0 / Commercial dual-licensed. See LICENSE and COMMERCIAL.md.",
        InstallPrivileges="limited", Languages="2052")
    add(product, "MajorUpgrade", DowngradeErrorMessage="A newer version of Freedive is already installed.")
    add(product, "MediaTemplate", EmbedCab="yes")
    add(product, "Icon", Id="FreediveIcon", SourceFile=str(ROOT / "src/freedive/winapp/assets/freedive.ico"))
    add(product, "Property", Id="ARPPRODUCTICON", Value="FreediveIcon")
    add(product, "Property", Id="ARPURLINFOABOUT", Value="https://github.com/wawo-123/freedive")
    add(product, "Property", Id="ARPHELPLINK", Value="https://github.com/wawo-123/freedive/blob/main/README_WINDOWS.md")
    add(product, "Property", Id="ARPNOREPAIR", Value="1")

    directory = add(product, "Directory", Id="TARGETDIR", Name="SourceDir")
    program_files = add(directory, "Directory", Id="LocalAppDataFolder", Name="LocalAppDataFolder")
    programs = add(program_files, "Directory", Id="ProgramsFolder", Name="Programs")
    install = add(programs, "Directory", Id="INSTALLDIR", Name="Freedive")
    add(directory, "Directory", Id="ProgramMenuFolder")
    add(directory, "Directory", Id="DesktopFolder")

    def file_component(parent, path, rel, *, shortcuts=False):
        comp = add(parent, "Component", Id=stable_id("c", rel), Guid=guid(rel),
                   Win64="yes", KeyPath="yes")
        attrs = {"Id": stable_id("f", rel), "Source": str(path), "Name": path.name}
        if shortcuts:
            attrs["KeyPath"] = "no"
        f = add(comp, "File", **attrs)
        if shortcuts:
            add(f, "Shortcut", Id="StartMenuShortcut", Directory="ProgramMenuFolder",
                Name="Freedive", WorkingDirectory="INSTALLDIR", Icon="FreediveIcon",
                Advertise="no", Description="Freedive for Windows")
            add(f, "Shortcut", Id="DesktopShortcut", Directory="DesktopFolder",
                Name="Freedive", WorkingDirectory="INSTALLDIR", Icon="FreediveIcon",
                Advertise="no", Description="Freedive for Windows")
        return comp

    file_component(install, PAYLOAD / "Freedive.exe", "Freedive.exe", shortcuts=True)
    dirs = {(): install}
    total = 0
    for path in sorted(PAYLOAD.rglob("*")):
        rel = path.relative_to(PAYLOAD).as_posix()
        if rel == "Freedive.exe":
            continue
        if path.is_dir():
            parent = dirs.get(tuple(rel.split("/")[:-1]))
            if parent is None:
                raise RuntimeError("missing parent for " + rel)
            dirs[tuple(rel.split("/"))] = add(parent, "Directory", Id=stable_id("d", rel), Name=path.name)
        else:
            total += 1
            file_component(dirs[tuple(rel.split("/")[:-1])], path, rel)

    feature = add(product, "Feature", Id="MainFeature", Title="Freedive for Windows", Level="1",
                  Description="Application, bundled runtime and documentation")
    for comp in install.iter("{" + NS + "}Component"):
        add(feature, "ComponentRef", Id=comp.get("Id"))

    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    wxs = BUILD / "Freedive.wxs"
    tree.write(wxs, encoding="utf-8", xml_declaration=True)
    print(f"wrote {wxs} ({total} payload files)", flush=True)
    obj = BUILD / "Freedive.wixobj"
    msi = DIST / f"Freedive-Windows-{VERSION}-x64.msi"
    subprocess.run([str(WIX / "candle.exe"), "-nologo", "-arch", "x64", str(wxs), "-o", str(obj)], check=True)
    subprocess.run([str(WIX / "light.exe"), "-nologo", "-sice:ICE38", "-sice:ICE43", "-sice:ICE64",
                    "-sice:ICE91", "-spdb", str(obj), "-o", str(msi)], check=True)
    print("built", msi, msi.stat().st_size, flush=True)


if __name__ == "__main__":
    build()

