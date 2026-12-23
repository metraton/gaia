"""Refuse reading or listing a sensitive path, in Bash and in the file tools.

The list of what is sensitive is ``sensitive_paths``; this module only decides
when a call READS or LISTS one. The refusal is categorical and carries no
approval: a credential's contents are not something a signature should put in
a transcript. Writes are not decided here -- an account-path write keeps its
signature route (``mutative_verbs`` for Bash, ``tool_policy`` for Write/Edit).

A read is recognized by the command that performs it: a Bash component whose
base command is a known reader or lister and that names a sensitive path, a
publishing command whose body file is one, code an interpreter runs (inline,
as a heredoc program or as a script file) with a path-shaped string literal
naming one, or a Read/Glob/Grep/list call whose path or pattern reaches one.
What the guard cannot see is stated rather than claimed: a path the code
assembles from pieces none of which names a secret, a program that opens the
file itself (``source .env``, ``git show HEAD:.env``), a copy made first and
read later, and a recursive search started above a sensitive directory
(``grep -r x ~``, Grep over the home directory).
"""

from __future__ import annotations

import ast
import json
import os
import re
import shlex
from pathlib import Path
from typing import Any, List, Mapping, Optional, Tuple

from .composition_rules import _strip_transparent_prefixes
from .sensitive_paths import (
    holds_credentials,
    first_sensitive_token,
    glob_selects_sensitive_name,
    pattern_reaches_sensitive_path,
    sensitive_path_label,
    sensitive_read_denial,
)
from .canonical_path import command_name
from .data_heredoc import data_heredoc_header, is_gaia_cli
from .nested_executors import nested_run
from .program_heredoc import heredoc_program
from .publish_attribution_guard import publishing_body_files
from .shell_grouping import strip_grouping_wrappers
from .shell_substitution import extract_substitutions
from .windows_operands import windows_readings

# Commands that print a file's contents, or list a directory's entries.
_READER_COMMANDS = frozenset({
    "cat", "tac", "head", "tail", "less", "more", "bat", "batcat", "nl",
    "od", "xxd", "hexdump", "strings", "base64", "base32",
    "sort", "uniq", "cut", "paste", "fold", "fmt", "rev", "column",
    "awk", "gawk", "mawk", "nawk", "sed",
    "grep", "egrep", "fgrep", "rg", "ag", "ack",
    "diff", "cmp", "comm", "jq", "yq", "openssl",
    "type", "gc", "get-content", "findstr", "certutil", "select-string", "sls",
    "import-csv", "ipcsv", "format-hex", "fhx",
})
_LISTER_COMMANDS = frozenset({
    "ls", "dir", "vdir", "tree", "find", "du", "exa", "eza", "lsd",
    "get-childitem", "gci",
})
# Programs that use or test a credential file without printing it; any other program reads it.
_CREDENTIAL_USERS = frozenset({
    "ssh", "ssh-add", "ssh-keygen", "ssh-copy-id", "sshfs", "git", "kubectl", "helm",
    "gcloud", "gsutil", "aws", "az", "docker", "terraform",
    "chmod", "chown", "chgrp", "rm", "rmdir", "unlink", "touch", "mkdir", "ln", "shred", "tee", "truncate",
    "cd", "pushd", "test", "[", "stat", "realpath", "readlink", "basename", "dirname",
    "echo", "printf", "export", "which", "source", ".",
})
_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
_QUOTED_LITERAL = re.compile(r"""(['"`])((?:\\.|(?!\1).)*)\1""", re.S)
# A program named by an expansion is unknown until the shell runs it.
_UNDETERMINED_PROGRAM_MARKS = ("$", "`")
# HTTP clients send a file they name (upload, form, body). These flags' values are
# never sent: a credential handed to TLS or auth, or a file the client writes.
_UPLOADERS = frozenset({"curl", "wget", "http", "https", "xh"})
_UPLOADER_WRITE_FLAGS = frozenset({
    "-o", "--output", "-O", "--output-document", "-c", "--cookie-jar", "-D", "--dump-header",
    "--trace", "--trace-ascii", "--stderr", "--etag-save", "--libcurl",
    "--output-file", "-a", "--append-output", "--save-cookies",
})
_UPLOADER_UNSENT_FLAGS = _UPLOADER_WRITE_FLAGS | {
    "--cacert", "--capath", "--cert", "-E", "--key", "--crlfile", "--pinnedpubkey",
    "--proxy-cacert", "--proxy-cert", "--proxy-key", "--netrc-file",
    "--ca-certificate", "--certificate", "--private-key", "--verify", "--cert-key",
    "--output-dir", "-P", "--directory-prefix",
}
_SHORT_FLAG_WITH_VALUE = re.compile(r"^-[A-Za-z].")
# Copy and transfer tools read every operand but the destination; each lists the
# flags whose next word is a value (an identity file is used, not copied).
_SSH_COPY_VALUE_FLAGS = frozenset({"-c", "-F", "-i", "-J", "-l", "-o", "-P", "-S", "-D", "-X", "-b", "-B", "-R"})
_COPIERS = {
    "cp": frozenset({"-S", "--suffix"}),
    "mv": frozenset({"-S", "--suffix"}),
    "install": frozenset({"-S", "--suffix", "-m", "--mode", "-o", "--owner", "-g", "--group"}),
    "scp": _SSH_COPY_VALUE_FLAGS,
    "sftp": _SSH_COPY_VALUE_FLAGS,
    "rsync": frozenset({"-e", "--rsh", "-f", "--filter", "--exclude", "--include", "-T", "--temp-dir",
                        "-B", "--block-size", "--password-file", "--log-file", "--port", "-M"}),
}
_COPY_TARGET_FLAGS = frozenset({"-t", "--target-directory"})
_TAR_VALUE_LETTERS = frozenset("fCbHKNVgX")
_TAR_CREATE_LETTERS = frozenset("cru")
# Windows shells and the flag after which the rest of the command line is the
# command they run.
_WINDOWS_SHELL_INLINE_FLAGS = {
    "cmd": ("/c", "/k"), "powershell": ("-c", "-command"), "pwsh": ("-c", "-command"),
}

# A sed that edits in place is a write; its verdict belongs to the write
# route, which asks for a signature on an account path.
_SED_IN_PLACE = re.compile(r"^(?:-[a-zA-Z]*i|--in-place)")

# find's name tests take a pattern, not a place: `find . -name .env` lists
# where .env files are, never what they hold.
_FIND_PATTERN_FLAGS = frozenset({
    "-name", "-iname", "-path", "-ipath", "-wholename", "-regex", "-iregex",
})

_JQ_GRAMMAR = (
    frozenset("nrjacsSeCMRhVb"),
    frozenset({
        "--null-input", "--raw-output", "--join-output", "--ascii-output", "--compact-output",
        "--slurp", "--exit-status", "--sort-keys", "--color-output", "--monochrome-output",
        "--tab", "--seq", "--stream", "--stream-errors", "--raw-input", "--raw-output0",
        "--unbuffered", "--args", "--jsonargs", "--binary",
    }),
    {"--indent": 1, "-L": 1, "--arg": 2, "--argjson": 2, "--slurpfile": 2, "--rawfile": 2},
    frozenset({"-f", "--from-file"}),
)
_GREP_GRAMMAR = (
    frozenset("EFGPiywxvcLloqsbHhnTZzrRaIU"),
    frozenset({
        "--recursive", "--dereference-recursive", "--ignore-case", "--no-ignore-case",
        "--invert-match", "--count", "--files-with-matches", "--files-without-match",
        "--line-number", "--with-filename", "--no-filename", "--only-matching", "--quiet",
        "--silent", "--word-regexp", "--line-regexp", "--extended-regexp", "--fixed-strings",
        "--basic-regexp", "--perl-regexp", "--null", "--null-data", "--text", "--no-messages",
        "--byte-offset", "--initial-tab", "--color", "--colour", "--line-buffered",
    }),
    {**dict.fromkeys(("-A", "-B", "-C", "-m", "-d", "-D"), 1), **dict.fromkeys((
        "--max-count", "--after-context", "--before-context", "--context", "--devices",
        "--directories", "--binary-files", "--label", "--include", "--exclude",
        "--exclude-dir", "--exclude-from", "--group-separator",
    ), 1)},
    frozenset({"-e", "-f", "--regexp", "--file"}),
)
_RG_GRAMMAR = (
    frozenset("iSswxvclnNHIoquUzaLFP"),
    frozenset({
        "--ignore-case", "--case-sensitive", "--smart-case", "--word-regexp", "--line-regexp",
        "--invert-match", "--count", "--count-matches", "--files-with-matches",
        "--files-without-match", "--line-number", "--no-line-number", "--with-filename",
        "--no-filename", "--only-matching", "--quiet", "--hidden", "--no-ignore",
        "--fixed-strings", "--multiline", "--pcre2", "--follow", "--json", "--vimgrep",
        "--no-heading", "--heading", "--trim", "--text", "--search-zip", "--unrestricted",
        "--one-file-system", "--null", "--color",
    }),
    {**dict.fromkeys(("-A", "-B", "-C", "-g", "-m", "-M", "-j", "-r", "-t", "-T", "-E"), 1), **dict.fromkeys((
        "--glob", "--iglob", "--type", "--type-not", "--max-count", "--max-depth", "--context",
        "--after-context", "--before-context", "--replace", "--threads", "--max-columns",
        "--encoding", "--sort", "--sortr", "--max-filesize", "--colors", "--path-separator",
    ), 1)},
    frozenset({"-e", "-f", "--regexp", "--file"}),
)
_AWK_GRAMMAR = (
    frozenset(), frozenset(),
    {"-F": 1, "-v": 1, "--field-separator": 1, "--assign": 1},
    frozenset({"-f", "-e", "--file", "--source"}),
)
_SED_GRAMMAR = (
    frozenset("nErsuz"),
    frozenset({
        "--quiet", "--silent", "--regexp-extended", "--separate", "--unbuffered",
        "--null-data", "--posix", "--sandbox", "--debug",
    }),
    {"-l": 1, "--line-length": 1},
    frozenset({"-e", "-f", "--expression", "--file"}),
)
_PROGRAM_TEXT_GRAMMARS = {
    "jq": _JQ_GRAMMAR, "gojq": _JQ_GRAMMAR, "jaq": _JQ_GRAMMAR, "yq": _JQ_GRAMMAR,
    "grep": _GREP_GRAMMAR, "egrep": _GREP_GRAMMAR, "fgrep": _GREP_GRAMMAR, "rg": _RG_GRAMMAR,
    "awk": _AWK_GRAMMAR, "gawk": _AWK_GRAMMAR, "mawk": _AWK_GRAMMAR, "nawk": _AWK_GRAMMAR,
    "sed": _SED_GRAMMAR,
}
_YQ_SUBCOMMANDS = frozenset({"e", "eval", "ea", "eval-all"})
_GH_FILTER_OPTIONS = frozenset({"--jq", "-q"})

_INPUT_REDIRECTS = frozenset({"<", "<>"})
_OTHER_REDIRECTS = frozenset({">", ">>", ">|", ">&", "&>", "&>>", "<<", "<<<", "<<-"})

def _components(command: str) -> List[str]:
    """The commands *command* runs, split on the operators the shell sees: one inside quotes is text."""
    from ..tools.shell_parser import parse_command

    return parse_command(command)


def _tokenize(component: str) -> List[str]:
    try:
        return shlex.split(component, posix=True)
    except ValueError:
        return component.split()


def _split_redirects(component: str) -> Tuple[List[str], List[str]]:
    """The words of *component* without its redirections, and the files it reads through ``<``."""
    lexer = shlex.shlex(component, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return _tokenize(component), []
    words: List[str] = []
    inputs: List[str] = []
    remaining = iter(tokens)
    for token in remaining:
        if token in _INPUT_REDIRECTS:
            inputs.append(next(remaining, ""))
        elif token in _OTHER_REDIRECTS:
            next(remaining, None)
        else:
            words.append(token)
    return words, inputs


def _sent_arguments(arguments: List[str]) -> List[str]:
    """The arguments of an HTTP client that may name a file it sends, attached short values split off."""
    sent: List[str] = []
    remaining = iter(arguments)
    for arg in remaining:
        flag = arg.split("=", 1)[0]
        if flag in _UPLOADER_UNSENT_FLAGS:
            if "=" not in arg:
                next(remaining, None)
        elif _SHORT_FLAG_WITH_VALUE.match(arg):
            if arg[:2] not in _UPLOADER_UNSENT_FLAGS:
                sent.append(arg[2:])
        else:
            sent.append(arg)
    return sent


def remote_copy_destination(command: str) -> str:
    """The scp or rsync component of *command* whose destination is another host, or ""."""
    for component in _components(command):
        tokens = _strip_transparent_prefixes(_tokenize(component.strip()))
        if not tokens or command_name(tokens[0]) not in ("scp", "rsync"):
            continue
        operands, _ = _copy_operands(command_name(tokens[0]), tokens[1:])
        if len(operands) >= 2 and not _is_local_operand(operands[-1]):
            return component.strip()
    return ""


def _is_local_operand(operand: str) -> bool:
    """True for a plain local path; every other spelling (host:, [v6]:, scheme://) names another host."""
    head = operand.split(":", 1)[0]
    return ":" not in operand or "/" in head


def copy_written_paths(command: str) -> List[str]:
    """The local destinations the copy and transfer tools in *command* write, and every place a program no grammar vouches for is handed."""
    from .protected_path_guard import unnamed_program_words

    written: List[str] = []
    for component in _components(command):
        tokens = _strip_transparent_prefixes(_tokenize(component.strip()))
        base = command_name(tokens[0]) if tokens else ""
        if base not in _COPIERS and base not in _CREDENTIAL_USERS and base not in _READER_COMMANDS:
            written += unnamed_program_words(tokens)
        if base not in _COPIERS or base == "sftp":
            continue
        operands, target_given = _copy_operands(base, tokens[1:])
        if len(operands) >= 2 and not target_given and _is_local_operand(operands[-1]):
            written.append(operands[-1])
    return written


def _first_copied_secret(sources: List[str], cwd: Optional[str]) -> str:
    """The first source that is a secret, or a directory whose whole copy would carry one."""
    return first_sensitive_token(sources, cwd) or next((s for s in sources if holds_credentials(s)), "")


def _tar_sources(arguments: List[str]) -> List[str]:
    """The files a tar that creates or appends to an archive reads; none for other modes."""
    creating = False
    sources: List[str] = []
    remaining = iter(arguments)
    for index, arg in enumerate(remaining):
        if arg in ("--create", "--append", "--update"):
            creating = True
        elif arg.startswith("--"):
            if "=" not in arg and arg in ("--file", "--directory", "--files-from", "--exclude-from"):
                next(remaining, None)
        elif arg.startswith("-") or index == 0:
            letters = arg.lstrip("-")
            creating = creating or bool(_TAR_CREATE_LETTERS.intersection(letters))
            for _ in range(sum(letter in _TAR_VALUE_LETTERS for letter in letters)):
                next(remaining, None)
        else:
            sources.append(arg)
    return sources if creating else []


def _copied_sources(base: str, arguments: List[str]) -> List[str]:
    """The operands a copy or transfer tool reads: every one but the destination."""
    operands, target_given = _copy_operands(base, arguments)
    if base == "sftp" or target_given or len(operands) < 2:
        return operands
    return operands[:-1]


def _copy_operands(base: str, arguments: List[str]) -> Tuple[List[str], bool]:
    """The operands of a copy or transfer tool, and whether a target-directory flag named its destination."""
    value_flags = _COPIERS[base]
    operands: List[str] = []
    target_given = False
    remaining = iter(arguments)
    for arg in remaining:
        if arg.split("=", 1)[0] in _COPY_TARGET_FLAGS:
            target_given = True
            if "=" not in arg:
                next(remaining, None)
        elif arg.startswith("-"):
            if arg in value_flags:
                next(remaining, None)
        else:
            operands.append(arg)
    return operands, target_given


def http_client_written_paths(command: str) -> List[str]:
    """The files the HTTP clients in *command* write through their output flags."""
    written: List[str] = []
    for component in _components(command):
        tokens = _strip_transparent_prefixes(_tokenize(component.strip()))
        if not tokens or command_name(tokens[0]) not in _UPLOADERS:
            continue
        for index, arg in enumerate(tokens[1:], start=2):
            flag, _, value = arg.partition("=")
            if flag in _UPLOADER_WRITE_FLAGS:
                written.append(value or (tokens[index] if index < len(tokens) else ""))
            elif _SHORT_FLAG_WITH_VALUE.match(arg) and arg[:2] in _UPLOADER_WRITE_FLAGS:
                written.append(arg[2:])
    return [path for path in written if path]


def _component_reads_sensitive(component: str, cwd: Optional[str]) -> str:
    """The sensitive path a component reads or lists as written, under its assignments and wrappers, or through what it executes."""
    from .mutative_verbs import _executor_floor_payloads, _peel_wrapper_readings

    hit = _component_reads_sensitive_as_written(component, cwd)
    if hit:
        return hit
    readings, peeled = _peel_wrapper_readings(component)
    for reading in readings if peeled else ():
        hit = reading.strip() != component.strip() and _component_reads_sensitive(reading, cwd)
        if hit:
            return hit
    nested = nested_run(_tokenize(component))
    hit = first_sensitive_token(nested.reads, cwd) if nested is not None else ""
    for payload in () if hit else _executor_floor_payloads(component):
        hit = reads_sensitive_path(payload, cwd)
        if hit:
            break
    return hit


def _program_text_index(base: str, arguments: List[str]) -> Optional[int]:
    """The index of the operand a filter, grep, awk or sed applies as its program, or None when the options are not all known or one supplies the program."""
    letters, switches, arities, program_options = _PROGRAM_TEXT_GRAMMARS[base]
    operands: List[int] = []
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        name, equals, _ = argument.partition("=")
        if argument == "--":
            operands += range(index + 1, len(arguments))
            break
        if argument == "-" or not argument.startswith("-"):
            operands.append(index)
        elif name in program_options:
            return None
        elif argument.startswith("--"):
            if name in arities and not equals:
                index += arities[name]
            elif name not in arities and name not in switches:
                return None
        else:
            for position, letter in enumerate(argument[1:], start=2):
                option = "-" + letter
                if option in program_options:
                    return None
                if option in arities:
                    index += arities[option] if position == len(argument) else 0
                    break
                if letter not in letters:
                    return None
        index += 1
    if base == "yq" and operands and arguments[operands[0]] in _YQ_SUBCOMMANDS:
        operands = operands[1:]
    return operands[0] if operands else None


def _without_program_text(base: str, arguments: List[str]) -> List[str]:
    """*arguments* without the filter or program a reader applies; every file it opens stays."""
    if base in _PROGRAM_TEXT_GRAMMARS:
        text = _program_text_index(base, arguments)
        return arguments if text is None else arguments[:text] + arguments[text + 1:]
    from .cli_aliases import is_cli

    if not is_cli(base, "gh"):
        return arguments
    kept: List[str] = []
    remaining = iter(arguments)
    for argument in remaining:
        if argument in _GH_FILTER_OPTIONS:
            next(remaining, None)
        elif not argument.startswith(("--jq=", "-q")):
            kept.append(argument)
    return kept


def _is_json_document(value: str) -> bool:
    """True when *value* is a JSON object or array: inline data, never a path."""
    if not value.lstrip().startswith(("{", "[")):
        return False
    try:
        json.loads(value)
    except ValueError:
        return False
    return True


def _gaia_read_candidates(tokens: List[str]) -> List[str]:
    """Every option value of the gaia CLI that is not a JSON document, spaced or after ``=``; every argument of another program named gaia."""
    arguments = tokens[1:]
    if not is_gaia_cli(tokens[0]):
        return arguments
    return [value for value in _option_values(arguments) if not _is_json_document(value)]


def _operand_words(arguments: List[str]) -> List[str]:
    """Every operand, and the value of every ``--option=value``, as the file it names: the places a program is handed."""
    from .protected_path_guard import operand_place

    return [operand_place(arg.split("=", 1)[1] if arg.startswith("-") else arg) for arg in arguments
            if not arg.startswith("-") or "=" in arg]


def _option_values(arguments: List[str]) -> List[str]:
    values = []
    for index, argument in enumerate(arguments):
        if argument.startswith("-") and argument != "-":
            _name, equals, value = argument.partition("=")
            values.append(value if equals else "".join(arguments[index + 1:index + 2]))
    return [value for value in values if value not in ("", "-")]


def _shipped_gaia_script_arguments(base: str, arguments: List[str], cwd: Optional[str]) -> Optional[List[str]]:
    """The arguments after a script of the installed Gaia's ``bin/`` that an interpreter runs, or None."""
    from .mutative_verbs import _HOOK_ROOT, SCRIPT_FILE_INTERPRETERS, _gaia_shipped_script, script_positional

    path = script_positional(base, arguments) if base in SCRIPT_FILE_INTERPRETERS else None
    if not path or path not in arguments:
        return None
    script = Path(os.path.join(cwd or os.getcwd(), os.path.expanduser(path)))
    if not _gaia_shipped_script(script) or not Path(os.path.realpath(script)).is_relative_to(_HOOK_ROOT / "bin"):
        return None
    return arguments[arguments.index(path) + 1:]


def _component_reads_sensitive_as_written(component: str, cwd: Optional[str]) -> str:
    words, inputs = _split_redirects(strip_grouping_wrappers(component))
    fed = first_sensitive_token(inputs, cwd)
    if fed:
        return fed
    if component.lstrip().startswith(_UNDETERMINED_PROGRAM_MARKS):
        return first_sensitive_token(words, cwd)
    tokens = _strip_transparent_prefixes(words)
    while tokens[:1] == ["--"]:
        tokens = tokens[1:]
    if not tokens:
        return ""
    published = first_sensitive_token(publishing_body_files(words, cwd or os.getcwd()) or [], cwd)
    if published:
        return published
    base = command_name(tokens[0])
    arguments = tokens[1:]
    if base == "gaia":
        return first_sensitive_token(_gaia_read_candidates(tokens), cwd)
    script_arguments = _shipped_gaia_script_arguments(base, arguments, cwd)
    if script_arguments is not None:
        return first_sensitive_token(_option_values(script_arguments), cwd)
    if base in _SHELLS and "-c" in arguments:
        inline = arguments[arguments.index("-c") + 1:]
        return reads_sensitive_path(inline[0], cwd) if inline else ""
    inline_flags = _WINDOWS_SHELL_INLINE_FLAGS.get(base, ())
    flag_index = next(
        (index for index, arg in enumerate(arguments) if arg.lower() in inline_flags), None,
    )
    if flag_index is not None:
        return reads_sensitive_path(" ".join(arguments[flag_index + 1:]), cwd)
    if tokens[0].startswith(_UNDETERMINED_PROGRAM_MARKS):
        return first_sensitive_token(arguments, cwd)
    if base in _UPLOADERS:
        return first_sensitive_token(_sent_arguments(arguments), cwd)
    if base == "tar":
        return _first_copied_secret(_tar_sources(arguments), cwd)
    if base in _COPIERS:
        return _first_copied_secret(_copied_sources(base, arguments), cwd)
    if base in _CREDENTIAL_USERS:
        return ""
    arguments = _without_program_text(base, arguments)
    if base not in _READER_COMMANDS and base not in _LISTER_COMMANDS:
        return first_sensitive_token(_operand_words(arguments), cwd)
    if base == "sed" and any(_SED_IN_PLACE.match(arg) for arg in arguments):
        return ""
    if base == "find":
        arguments = [
            arg for index, arg in enumerate(arguments)
            if index == 0 or arguments[index - 1] not in _FIND_PATTERN_FLAGS
        ]
    return first_sensitive_token(arguments, cwd)


def reads_sensitive_path(command: str, cwd: Optional[str] = None) -> str:
    """The sensitive path *command* reads or lists, or "" when it reads none.

    Components are split on shell operators so a read in one is never tied
    to a harmless command in another, and command substitutions are scanned
    because they run before the command that holds them.
    """
    if not command:
        return ""
    pieces = list(_components(command))
    for inner in extract_substitutions(command):
        pieces.extend(_components(inner))
    for component in pieces:
        component = component.strip()
        if component:
            hit = _component_reads_sensitive(component, cwd)
            if hit:
                return hit
    return ""


def _string_literals(code: str, interpreter: str) -> List[str]:
    if interpreter.startswith("python"):
        try:
            tree = ast.parse(code)
        except (SyntaxError, ValueError):
            tree = None
        if tree is not None:
            return [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    return [match.group(2) for match in _QUOTED_LITERAL.finditer(code)]


def _names_a_path(literal: str) -> bool:
    return "/" in literal or "\\" in literal or literal.startswith((".", "~", "$", "%"))


def _secret_in_code(code: str, interpreter: str, cwd: Optional[str]) -> str:
    if interpreter in _SHELLS:
        return reads_sensitive_path(code, cwd)
    return first_sensitive_token(
        (literal for literal in _string_literals(code, interpreter) if _names_a_path(literal)), cwd,
    )


def _interpreter_code(tokens: List[str], cwd: Optional[str]) -> Tuple[str, str]:
    """The interpreter of *tokens* and the code it runs (inline, or its script file read), else ``("", "")``."""
    from .mutative_verbs import INLINE_CODE_MAP, SCRIPT_FILE_INTERPRETERS, _read_script_content, script_positional

    base = command_name(tokens[0])
    arguments = tokens[1:]
    inline_flags = INLINE_CODE_MAP.get(base, frozenset())
    for index, argument in enumerate(arguments[:-1]):
        if argument in inline_flags:
            return base, arguments[index + 1]
    path = script_positional(base, arguments) if base in SCRIPT_FILE_INTERPRETERS else None
    return (base, _read_script_content(path, cwd) or "") if path else ("", "")


def code_reads_sensitive(command: str, cwd: Optional[str] = None) -> str:
    """The sensitive path named in code an interpreter runs -- inline, as its heredoc program, or as a script file -- or ""."""
    from ..tools.shell_parser import parse_command, shell_words

    program = heredoc_program(command)
    if program is not None:
        return _secret_in_code(program.body, program.interpreter, cwd)
    for component in parse_command(command):
        tokens = _strip_transparent_prefixes(shell_words(component))
        interpreter, code = _interpreter_code(tokens, cwd) if tokens else ("", "")
        hit = _secret_in_code(code, interpreter, cwd) if code else ""
        if hit:
            return hit
    return ""


_MEMORY_WRITE_VERBS = frozenset({"add", "append", "reclassify", "link"})
_MEMORY_TEXT_OPTIONS = frozenset({"--body", "--description", "--method"})


def memory_text_as_data(command: str) -> Optional[str]:
    """*command* with its memory-write text values blanked, when it is one plain trusted ``gaia memory`` write; else None.

    Only a line the shell runs as exactly one command with no substitution
    qualifies, so a read or a mutation anywhere else on it is judged whole.
    """
    import shlex

    from ..tools.shell_parser import parse_command, shell_words

    components = parse_command(command)
    if len(components) != 1 or extract_substitutions(command):
        return None
    words = shell_words(components[0])
    if len(words) < 3 or not is_gaia_cli(words[0]) or words[1] != "memory" or words[2] not in _MEMORY_WRITE_VERBS:
        return None
    kept, blank_next = [], False
    for word in words:
        name, equals, _value = word.partition("=")
        if blank_next:
            word, blank_next = "x", False
        elif name in _MEMORY_TEXT_OPTIONS:
            word, blank_next = (f"{name}=x", False) if equals else (word, True)
        kept.append(word)
    return shlex.join(kept)


def check(command: str, cwd: Optional[str] = None, program: Optional[str] = None) -> Tuple[bool, Optional[str]]:
    """Bash entry point: ``(True, None)`` or ``(False, reason)``.

    *program* is the command as written, heredoc bodies included, when
    *command* had them removed; the code an interpreter runs is read from it.
    """
    elided = memory_text_as_data(program or command)
    if elided is not None:
        command = program = elided
    header = data_heredoc_header(program or command)
    if header is not None:
        command = program = header
    hit = (
        reads_sensitive_path(command, cwd)
        or next(filter(None, (reads_sensitive_path(windows, cwd) for windows in windows_readings(command))), None)
        or code_reads_sensitive(program or command, cwd)
    )
    if not hit:
        return True, None
    return False, sensitive_read_denial(hit, sensitive_path_label(hit, cwd) or "directory holding credentials")


def check_file_tool(
    tool_name: str, tool_input: Mapping[str, Any], cwd: Optional[str] = None,
) -> Optional[str]:
    """The refusal for a Read/Glob/Grep/LS call that reaches a sensitive path, or None.

    Tool inputs use Claude Code's names (``file_path``, ``path``, ``pattern``,
    ``glob``); the OpenCode adapter normalizes its own before policy runs.
    """
    tool = tool_name.lower()
    if tool not in ("read", "glob", "grep", "ls"):
        return None
    path = str(tool_input.get("file_path") or tool_input.get("path") or "")
    label = sensitive_path_label(path, cwd) if path else ""
    target = path
    if not label and tool == "glob":
        pattern = str(tool_input.get("pattern") or "")
        label = pattern_reaches_sensitive_path(pattern, path or (cwd or ""))
        target = pattern
    if not label and tool == "grep":
        include = str(tool_input.get("glob") or "")
        if include and glob_selects_sensitive_name(include):
            label, target = "file-name pattern selecting credentials", include
        elif include:
            label = pattern_reaches_sensitive_path(include, path or (cwd or ""))
            target = include
    if not label:
        return None
    return sensitive_read_denial(target, label)
