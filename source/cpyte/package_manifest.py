"""
Package manifest system for Cpyte package extensions.

This module handles parsing and validation of package manifests that declare
extension capabilities like keywords, operators, tags, and parser hooks.
"""

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class CapabilityDeclaration:
    """Represents a package's extension capabilities."""

    keywords: set[str] = field(default_factory=set)
    operators: set[str] = field(default_factory=set)
    tags: set[str] = field(default_factory=set)
    macros: set[str] = field(default_factory=set)
    custom_types: set[str] = field(default_factory=set)


@dataclass
class ExtensionHooks:
    """Represents extension hook files provided by a package."""

    lexer_hooks: list[str] = field(default_factory=list)
    parser_hooks: list[str] = field(default_factory=list)
    semantic_hooks: list[str] = field(default_factory=list)
    transform_hooks: list[str] = field(default_factory=list)
    codegen_hooks: list[str] = field(default_factory=list)
    optimize_hooks: list[str] = field(default_factory=list)
    build_hooks: list[str] = field(default_factory=list)
    symbol_hooks: list[str] = field(default_factory=list)
    runtime_hooks: list[str] = field(default_factory=list)
    lifecycle_hooks: list[str] = field(default_factory=list)

    def all_hook_files(self) -> list[str]:
        """Every declared hook file, de-duplicated, order preserved."""
        seen: set[str] = set()
        result: list[str] = []
        for group in (
            self.lexer_hooks,
            self.parser_hooks,
            self.semantic_hooks,
            self.transform_hooks,
            self.codegen_hooks,
            self.optimize_hooks,
            self.build_hooks,
            self.symbol_hooks,
            self.runtime_hooks,
            self.lifecycle_hooks,
        ):
            for path in group:
                if path not in seen:
                    seen.add(path)
                    result.append(path)
        return result

    def parser_phase_hooks(self) -> list[str]:
        """Hook files that must be loaded before lexing/parsing."""
        return _dedupe(self.lexer_hooks + self.parser_hooks)

    def deferred_hooks(self) -> list[str]:
        """Hook files installed when the package is imported."""
        return _dedupe(
            self.semantic_hooks
            + self.transform_hooks
            + self.codegen_hooks
            + self.optimize_hooks
            + self.build_hooks
            + self.symbol_hooks
            + self.runtime_hooks
        )


def _dedupe(paths: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for path in paths:
        if path not in seen:
            seen.add(path)
            result.append(path)
    return result


def package_name_from_import(module: str) -> str | None:
    """Return the CPM package name referenced by an import specifier.

    Accepts both canonical ``group.pkg[.sub]`` and legacy
    ``@group/pkg[/sub]`` spellings. File imports (``*.cpy``, ``*.c``,
    ``*.h``) are not CPM packages and return ``None``.
    """
    if not module or module.endswith((".cpy", ".c", ".cc", ".h", ".ll")):
        return None
    spec = module.strip().strip("\"'")
    if spec.endswith((".cpy", ".c", ".cc", ".h", ".ll")):
        return None
    if spec.startswith("@"):
        parts = [p for p in spec[1:].replace(".", "/").split("/") if p]
        if not parts:
            return None
        return parts[1] if len(parts) >= 2 else parts[0]
    parts = [p for p in spec.split(".") if p]
    if not parts:
        return None
    if parts[0] == "std" and len(parts) >= 2:
        return parts[1]
    # Canonical ``group.pkg[.sub...]``: the package's base name is ``pkg``,
    # matching the directory name used by iter_cpm_version_dirs.
    return parts[1] if len(parts) >= 2 else parts[0]


@dataclass
class PackageManifest:
    """Complete package manifest with metadata and capabilities."""

    name: str
    version: str
    capabilities: CapabilityDeclaration = field(default_factory=CapabilityDeclaration)
    extensions: ExtensionHooks = field(default_factory=ExtensionHooks)
    dependencies: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    # Path information
    package_dir: str | None = None
    manifest_path: str | None = None


class ManifestError(Exception):
    """Raised when manifest parsing or validation fails."""


_SEMVER_RE = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)


def _cpm_version_key(version: str):
    match = _SEMVER_RE.fullmatch(version)
    if match is None:
        return (0, 0, 0, 0, 0, (), version.lower())
    major, minor, patch = (int(match.group(i)) for i in (1, 2, 3))
    prerelease = match.group(4)
    identifiers = ()
    if prerelease:
        identifiers = tuple(
            (0, int(part)) if part.isdigit() else (1, part.lower())
            for part in prerelease.split(".")
        )
    return (1, major, minor, patch, int(prerelease is None), identifiers, "")


def sort_cpm_versions(versions: list[str]) -> list[str]:
    """Sort installed CPM version directory names from newest to oldest."""
    return sorted(versions, key=_cpm_version_key, reverse=True)


class ManifestValidator:
    """Validates package manifests for correctness and security."""

    # Reserved keywords that packages cannot override
    RESERVED_KEYWORDS = {
        "def",
        "class",
        "return",
        "if",
        "else",
        "elif",
        "while",
        "for",
        "in",
        "break",
        "continue",
        "public",
        "private",
        "static",
        "virtual",
        "override",
        "import",
        "true",
        "false",
        "null",
        "True",
        "False",
        "and",
        "or",
        "not",
        "print",
        "input",
        "input_str",
        "input_big",
        "switch",
        "case",
        "default",
        "new",
        "struct",
        "sizeof",
        "ref",
        "int64",
        "uint64",
        "let",
        "try",
        "except",
        "raise",
        "asm",
    }

    # Reserved operators that packages cannot override
    RESERVED_OPERATORS = {
        "+",
        "-",
        "*",
        "/",
        "//",
        "%",
        "**",
        "==",
        "!=",
        "<",
        ">",
        "<=",
        ">=",
        "&",
        "|",
        "^",
        "~",
        "<<",
        ">>",
        "&&",
        "||",
        "!",
        "=",
        "+=",
        "-=",
        "*=",
        "/=",
        "//=",
        "->",
        ".",
        "[",
        "]",
        "(",
        ")",
        "{",
        "}",
        ",",
        ":",
        ";",
    }

    @classmethod
    def validate_manifest(cls, manifest: PackageManifest) -> list[str]:
        """
        Validate a package manifest and return list of validation errors.

        Args:
            manifest: The package manifest to validate

        Returns:
            List of error messages (empty if valid)
        """
        errors = []

        # Check for reserved keyword conflicts
        keyword_conflicts = manifest.capabilities.keywords & cls.RESERVED_KEYWORDS
        if keyword_conflicts:
            errors.append(
                f"Package '{manifest.name}' attempts to override reserved keywords: "
                f"{', '.join(sorted(keyword_conflicts))}"
            )

        # Check for reserved operator conflicts
        operator_conflicts = manifest.capabilities.operators & cls.RESERVED_OPERATORS
        if operator_conflicts:
            errors.append(
                f"Package '{manifest.name}' attempts to override reserved operators: "
                f"{', '.join(sorted(operator_conflicts))}"
            )

        # Validate keyword format (must be valid identifiers)
        for keyword in manifest.capabilities.keywords:
            if not cls._is_valid_identifier(keyword):
                errors.append(
                    f"Package '{manifest.name}' has invalid keyword '{keyword}': "
                    "must be a valid identifier"
                )

        # Validate operator format (must be non-empty strings)
        for operator in manifest.capabilities.operators:
            if not operator or not isinstance(operator, str):
                errors.append(
                    f"Package '{manifest.name}' has invalid operator: '{operator}'"
                )

        # Validate tag format (should start with @)
        for tag in manifest.capabilities.tags:
            if not tag.startswith("@"):
                errors.append(
                    f"Package '{manifest.name}' has invalid tag '{tag}': "
                    "tags must start with '@'"
                )
            if not cls._is_valid_identifier(tag[1:]):
                errors.append(
                    f"Package '{manifest.name}' has invalid tag '{tag}': "
                    "tag name must be a valid identifier"
                )

        # Validate hook file paths exist if package_dir is provided
        if manifest.package_dir:
            for hook in manifest.extensions.all_hook_files():
                hook_path = os.path.join(manifest.package_dir, hook)
                if not os.path.exists(hook_path):
                    errors.append(
                        f"Package '{manifest.name}' hook file not found: {hook}"
                    )

        return errors

    @staticmethod
    def _is_valid_identifier(name: str) -> bool:
        """Check if a string is a valid identifier."""
        if not name:
            return False
        if not (name[0].isalpha() or name[0] == "_"):
            return False
        return all(c.isalnum() or c == "_" for c in name)


class ManifestParser:
    """Parses package manifest files into PackageManifest objects."""

    @staticmethod
    def parse_file(manifest_path: str) -> PackageManifest:
        """
        Parse a package manifest file.

        Args:
            manifest_path: Path to the manifest JSON file

        Returns:
            Parsed PackageManifest object

        Raises:
            ManifestError: If parsing fails
        """
        if not os.path.exists(manifest_path):
            raise ManifestError(f"Manifest file not found: {manifest_path}")

        try:
            with open(manifest_path, "r") as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            raise ManifestError(f"Invalid JSON in manifest: {e}")
        except OSError as e:
            raise ManifestError(f"Failed to read manifest: {e}")

        return ManifestParser.parse_dict(data, manifest_path)

    @staticmethod
    def parse_dict(
        data: dict[str, Any], manifest_path: str | None = None
    ) -> PackageManifest:
        """
        Parse manifest data from a dictionary.

        Args:
            data: Dictionary containing manifest data
            manifest_path: Optional path to the manifest file

        Returns:
            Parsed PackageManifest object

        Raises:
            ManifestError: If required fields are missing or invalid
        """
        # Required fields
        if "name" not in data:
            raise ManifestError("Manifest missing required field: 'name'")
        if "version" not in data:
            raise ManifestError("Manifest missing required field: 'version'")

        name = data["name"]
        version = data["version"]

        if not isinstance(name, str) or not name:
            raise ManifestError("Invalid package name: must be non-empty string")
        if not isinstance(version, str) or not version:
            raise ManifestError("Invalid version: must be non-empty string")

        # Parse capabilities
        capabilities_data = data.get("capabilities", {})
        capabilities = CapabilityDeclaration(
            keywords=set(capabilities_data.get("keywords", [])),
            operators=set(capabilities_data.get("operators", [])),
            tags=set(capabilities_data.get("tags", [])),
            macros=set(capabilities_data.get("macros", [])),
            custom_types=set(capabilities_data.get("custom_types", [])),
        )

        # Parse extension hooks
        extensions_data = data.get("extensions", {})
        extensions = ExtensionHooks(
            lexer_hooks=extensions_data.get("lexer_hooks", []),
            parser_hooks=extensions_data.get("parser_hooks", []),
            semantic_hooks=extensions_data.get("semantic_hooks", []),
            transform_hooks=extensions_data.get("transform_hooks", []),
            codegen_hooks=extensions_data.get("codegen_hooks", []),
            optimize_hooks=extensions_data.get("optimize_hooks", []),
            build_hooks=extensions_data.get("build_hooks", []),
            symbol_hooks=extensions_data.get("symbol_hooks", []),
            runtime_hooks=extensions_data.get("runtime_hooks", []),
            lifecycle_hooks=extensions_data.get("lifecycle_hooks", []),
        )

        # Parse dependencies
        dependencies = data.get("dependencies", [])
        if not isinstance(dependencies, list):
            raise ManifestError("Invalid dependencies: must be a list")

        # Parse metadata
        metadata = data.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ManifestError("Invalid metadata: must be a dictionary")

        # Determine package directory
        package_dir = None
        if manifest_path:
            package_dir = os.path.dirname(manifest_path)

        manifest = PackageManifest(
            name=name,
            version=version,
            capabilities=capabilities,
            extensions=extensions,
            dependencies=dependencies,
            metadata=metadata,
            package_dir=package_dir,
            manifest_path=manifest_path,
        )

        return manifest

    @staticmethod
    def validate_and_parse(manifest_path: str) -> PackageManifest:
        """
        Parse and validate a manifest file in one step.

        Args:
            manifest_path: Path to the manifest JSON file

        Returns:
            Validated PackageManifest object

        Raises:
            ManifestError: If parsing or validation fails
        """
        manifest = ManifestParser.parse_file(manifest_path)
        errors = ManifestValidator.validate_manifest(manifest)

        if errors:
            error_msg = f"Manifest validation failed for '{manifest.name}':\n"
            error_msg += "\n".join(f"  - {err}" for err in errors)
            raise ManifestError(error_msg)

        return manifest


class ManifestRegistry:
    """
    Global registry for loaded package manifests.

    This registry maintains the collection of all loaded package manifests
    and provides methods for querying capabilities across all packages.
    """

    def __init__(self):
        self._manifests: dict[str, PackageManifest] = {}
        self._keywords: dict[str, str] = {}  # keyword -> package_name
        self._operators: dict[str, str] = {}  # operator -> package_name
        self._tags: dict[str, str] = {}  # tag -> package_name

    def register(self, manifest: PackageManifest) -> None:
        """
        Register a package manifest in the global registry.

        Args:
            manifest: The manifest to register

        Raises:
            ManifestError: If there are capability conflicts
        """
        package_name = manifest.name

        # Check for conflicts with existing registrations
        for keyword in manifest.capabilities.keywords:
            existing = self._keywords.get(keyword)
            if existing and existing != package_name:
                raise ManifestError(
                    f"Keyword conflict: '{keyword}' is already registered by package '{existing}'"
                )

        for operator in manifest.capabilities.operators:
            existing = self._operators.get(operator)
            if existing and existing != package_name:
                raise ManifestError(
                    f"Operator conflict: '{operator}' is already registered by package '{existing}'"
                )

        for tag in manifest.capabilities.tags:
            existing = self._tags.get(tag)
            if existing and existing != package_name:
                raise ManifestError(
                    f"Tag conflict: '{tag}' is already registered by package '{existing}'"
                )

        # Register the manifest
        self._manifests[package_name] = manifest

        # Index capabilities
        for keyword in manifest.capabilities.keywords:
            self._keywords[keyword] = package_name

        for operator in manifest.capabilities.operators:
            self._operators[operator] = package_name

        for tag in manifest.capabilities.tags:
            self._tags[tag] = package_name

    def get_manifest(self, package_name: str) -> PackageManifest | None:
        """Get a manifest by package name."""
        return self._manifests.get(package_name)

    def is_loaded(self, package_name: str) -> bool:
        """Check if a package manifest is already loaded."""
        return package_name in self._manifests

    def get_all_manifests(self) -> dict[str, PackageManifest]:
        """Get all registered manifests."""
        return self._manifests.copy()

    def get_keywords(self) -> set[str]:
        """Get all registered keywords."""
        return set(self._keywords.keys())

    def get_operators(self) -> set[str]:
        """Get all registered operators."""
        return set(self._operators.keys())

    def get_tags(self) -> set[str]:
        """Get all registered tags."""
        return set(self._tags.keys())

    def get_keyword_owner(self, keyword: str) -> str | None:
        """Get the package name that owns a keyword."""
        return self._keywords.get(keyword)

    def get_operator_owner(self, operator: str) -> str | None:
        """Get the package name that owns an operator."""
        return self._operators.get(operator)

    def get_tag_owner(self, tag: str) -> str | None:
        """Get the package name that owns a tag."""
        return self._tags.get(tag)

    def clear(self) -> None:
        """Clear all registered manifests."""
        self._manifests.clear()
        self._keywords.clear()
        self._operators.clear()
        self._tags.clear()


# Global manifest registry instance
_global_registry = ManifestRegistry()


def get_global_registry() -> ManifestRegistry:
    """Get the global manifest registry instance."""
    return _global_registry


def reset_global_registry() -> None:
    """Reset the global manifest registry (useful for testing)."""
    _global_registry.clear()


def cpm_module_roots(
    workspace_root: str | None = None,
    filedir: str | None = None,
    home: str | None = None,
) -> list[str]:
    """Return the CPM module roots to search, in priority order.

    CPM installs manifest-driven dependencies under
    ``<project>/.cpm/modules`` but direct ``cpm install <pkg>`` packages
    under ``~/.cpm/modules``.  Accept both layouts so a package is found
    regardless of how it was installed.

    ``filedir`` is only used as a fallback when no workspace root is known
    (the compiler's library API can be given a filepath without a workspace).
    ``home`` exists for tests; production callers use ``~``.
    """
    roots: list[str] = []

    def add(path: str | None) -> None:
        if not path:
            return
        path = os.path.abspath(os.path.normpath(path))
        if path not in roots:
            roots.append(path)

    if workspace_root:
        add(os.path.join(workspace_root, ".cpm", "modules"))
    elif filedir:
        add(os.path.join(filedir, "..", ".cpm", "modules"))

    add(os.path.join(home or os.path.expanduser("~"), ".cpm", "modules"))
    return roots


def iter_cpm_version_dirs(cpm_root: str, package_names: set[str] | None = None):
    """Yield (package_name, version_dir) for installed CPM packages.

    Handles both layouts found under a CPM modules root:

        ``<name>/<version>/``            unscoped packages
        ``@scope/<name>/<version>/``     scoped packages (e.g. @std/json)

    Only the highest installed version of each package is yielded, mirroring
    CPM's "latest version wins" semantics.

    When ``package_names`` is given (base names, e.g. ``{"json"}``), only
    those packages are inspected. Large projects with many installed CPM
    packages avoid walking/parsing every unrelated package on each LSP edit.
    """
    if not os.path.isdir(cpm_root):
        return

    def _versions(entry_dir: str) -> list[str]:
        return sort_cpm_versions(
            [
                d
                for d in os.listdir(entry_dir)
                if os.path.isdir(os.path.join(entry_dir, d))
            ]
        )

    try:
        tops = sorted(os.listdir(cpm_root))
    except OSError:
        return

    for top in tops:
        top_dir = os.path.join(cpm_root, top)
        if not os.path.isdir(top_dir):
            continue

        if top.startswith("@"):
            # Scoped group: @scope/<name>/<version>
            try:
                names = sorted(os.listdir(top_dir))
            except OSError:
                continue
            for name in names:
                if package_names is not None and name not in package_names:
                    continue
                name_dir = os.path.join(top_dir, name)
                if not os.path.isdir(name_dir):
                    continue
                versions = _versions(name_dir)
                if versions:
                    yield f"{top}/{name}", os.path.join(name_dir, versions[0])
        else:
            if package_names is not None and top not in package_names:
                continue
            versions = _versions(top_dir)
            if versions:
                yield top, os.path.join(top_dir, versions[0])
