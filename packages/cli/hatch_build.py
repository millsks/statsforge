"""Put the starting files for `statsforge init` in the package. The repository keeps them at its top level."""

from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class TemplateHook(BuildHookInterface):
    def initialize(self, version, build_data):
        if version == "editable":
            return  # a copy of the repository uses the originals
        here = Path(self.root)
        repository = here.parents[1]
        # A source package already holds its own copy.
        source = repository if (repository / "packages" / "cli" / "hatch_build.py").exists() else here / "template"
        target = "template" if self.target_name == "sdist" else "statsforge/template"
        files = [source / "statsforge.toml", *source.glob("packs/*/pack.toml")]
        files += [file for file in source.glob("examples/*/**/*") if file.is_file()]
        for file in sorted(files):
            build_data["force_include"][str(file)] = f"{target}/{file.relative_to(source).as_posix()}"
