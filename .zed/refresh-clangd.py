"""Run python .zed/refresh-clangd.py after changing project settings or the headers below."""
import json
import re
import shutil
import subprocess
from pathlib import Path

output = Path(__file__).resolve().parent
src = output.parent / "src"
overlay = output / "clangd-overlay.json"
msbuild = Path(shutil.which("msbuild") or "MSBuild.exe")
amd64 = msbuild.parent / "amd64" / "MSBuild.exe"
projects = [
    "AppInstallerCLICore",
    "AppInstallerCLI",
    "AppInstallerCLITests",
    "AppInstallerCommonCore",
    "AppInstallerSharedLib",
    "AppInstallerRepositoryCore",
    "Microsoft.Management.Configuration",
    "Microsoft.Management.Deployment",
    "WindowsPackageManager"
]

# Clang rejects these MSVC constructs. Only clangd sees the adjusted headers.
edits = {
    "AppInstallerSharedLib/Public/AppInstallerLanguageUtilities.h": [
        (b"m_data[E].emplace<", b"m_data[E].template emplace<"),
    ],
    "AppInstallerSharedLib/Public/winget/Resources.h": [
        (b"WINGET_WIDE_STRINGIFY(#_id_) ## sv", b"WINGET_WIDE_STRINGIFY(#_id_)"),
    ],
    "AppInstallerCLICore/ConfigurationContext.h": [
        (b"(ConfigurationContext&) = delete;", b"(const ConfigurationContext&) = delete;"),
    ],
}

roots = []
for relative, replacements in edits.items():
    header = src / relative
    copy = output / ("clangd-" + header.name)
    content = header.read_bytes()
    for before, after in replacements:
        content = content.replace(before, after)
    copy.write_bytes(content)
    roots.append({"type": "file", "name": str(header), "external-contents": str(copy)})
# Each project's precompiled header makes its includes available to its sources.
for project in projects:
    header = src / project / "pch.h"
    if header.is_file():
        copy = output / ("clangd-" + project + "-pch.h")
        copy.write_bytes(b"// IWYU pragma: begin_exports\n" + header.read_bytes() + b"\n// IWYU pragma: end_exports\n")
        roots.append({"type": "file", "name": str(header), "external-contents": str(copy)})
overlay.write_text(json.dumps({
    "version": 0, "case-sensitive": False, "use-external-names": False, "roots": roots
}), encoding="utf-8")

commands = []
for project in projects:
    directory = src / project
    data = subprocess.check_output([
        amd64 if amd64.exists() else msbuild, directory / (project + ".vcxproj"),
        "/nologo", f"/p:SolutionDir={src}\\", "/p:Configuration=Debug", "/p:Platform=x64",
        "/p:VcpkgManifestInstall=false", "/getItem:ClCompile,ClInclude",
    ])
    items = json.loads(data.decode("utf-8-sig"))["Items"]
    header_args = None
    for item in items["ClCompile"]:
        file = Path(item["FullPath"])
        if item.get("ExcludedFromBuild", "").lower() == "true" or not file.is_file():
            continue
        if file.suffix.lower() not in {".cpp", ".c", ".cc", ".cxx"}:
            continue
        args = ["clang-cl", "/MDd", "-Xclang", "-ivfsoverlay", "-Xclang", str(overlay)]
        if file.suffix.lower() != ".c":
            standard = item.get("LanguageStandard", "stdcpp17").replace("stdcpp", "c++")
            args += ["/std:" + standard, "/EHsc", "/permissive-"]
        defines = item.get("PreprocessorDefinitions", "").split(";")
        defines += re.findall(r"/D\s*(\w+)", item.get("AdditionalOptions", ""))
        args += ["/D" + value for value in defines if value]
        for path in item.get("AdditionalIncludeDirectories", "").split(";"):
            if path:
                args.append("/I" + str((directory / path.strip('"')).resolve()))
        # Use the same WinRT projection before the tests generate their own headers.
        if project == "AppInstallerCLITests":
            args.append("/I" + str(src / "AppInstallerCLICore/x64/Debug/Generated Files"))
        for path in item.get("ForcedIncludeFiles", "").split(";"):
            if path:
                args.append("/FI" + path.strip('"'))
        commands.append({"directory": str(directory), "file": str(file), "arguments": args + [str(file)]})
        if header_args is None and item.get("PrecompiledHeader") == "Use":
            pch = directory / item.get("PrecompiledHeaderFile", "pch.h")
            if pch.is_file():
                header_args = args + ["-xc++-header", "/FI" + str(pch)]

    # Parse standalone headers in the same context as their project's sources.
    if header_args:
        for item in items["ClInclude"]:
            header = Path(item["FullPath"])
            if header != pch and header.is_file() and header.is_relative_to(directory):
                commands.append({"directory": str(directory), "file": str(header),
                                 "arguments": header_args + [str(header)]})

(output / "compile_commands.json").write_text(json.dumps(commands), encoding="utf-8")
print(f"Generated {len(commands)} compile commands for x64 Debug.")

