#!/usr/bin/env python3
"""
Apply the ReShade Testing Initiative fixes to crosire/reshade's tools/fxc.cpp
(ReShade 6.9).

1. tools/fxc.cpp sets up a preprocessor environment that diverges from the one
   source/runtime.cpp sets up before compiling the same effects: ReShadeFXC
   rejects effects the runtime compiles fine (no compatibility macros), and
   silently compiles the wrong branch of others (no __RENDERER__).
2. `-E <name>` with a name that does not exist fails with no message at all,
   and entry point names are generated, so a user cannot guess them: say so
   and list them. `--list-entry-points` lists them and exits.
3. Several entry points in one run: -E can be repeated, or --all-entry-points
   given. The effect is parsed once and the entry points are assembled in
   parallel (-j threads); -Fo out.cso writes out.<entry point>.cso.

ReShade 6.9 fixed the others this script used to apply (--invert-y passed as
the 16-bit-types argument, an empty file for --spirv without -E, -Fc).

usage: fxc-fix.py <path to reshade checkout>
"""
import sys
import pathlib

# --- 1: the runtime's preprocessor environment -------------------------------

ENV_OLD = '''	pp.add_macro_definition("__RESHADE__", std::to_string(VERSION_MAJOR * 10000 + VERSION_MINOR * 100 + VERSION_REVISION));
	pp.add_macro_definition("BUFFER_WIDTH", buffer_width);
	pp.add_macro_definition("BUFFER_HEIGHT", buffer_height);
	pp.add_macro_definition("BUFFER_RCP_WIDTH", "(1.0 / BUFFER_WIDTH)");
	pp.add_macro_definition("BUFFER_RCP_HEIGHT", "(1.0 / BUFFER_HEIGHT)");
	pp.add_macro_definition("BUFFER_COLOR_SPACE", "1"); // reshade::api::color_space::srgb
	pp.add_macro_definition("BUFFER_COLOR_FORMAT", "28"); // reshade::api::format::r8g8b8a8_unorm
	pp.add_macro_definition("BUFFER_COLOR_BIT_DEPTH", "8");

	if (!pp.append_file(source_file))
'''

ENV_NEW = '''	// Mirror the renderer ID the runtime would report for the selected back end,
	// so that effects branching on __RENDERER__ take the same path here as they
	// do in ReShade. Left undefined, __RENDERER__ evaluates to 0 in #if and every
	// such effect silently compiles its fallback path.
	unsigned int renderer_id;
	if (generate_spirv)
		renderer_id = 0x20000; // Vulkan
	else if (generate_glsl)
		renderer_id = vulkan_semantics ? 0x20000 : 0x10000; // Vulkan / OpenGL
	else if (shader_model >= 51)
		renderer_id = 0xc000; // D3D12
	else if (shader_model >= 50)
		renderer_id = 0xb000; // D3D11
	else if (shader_model >= 41)
		renderer_id = 0xa100; // D3D10.1
	else if (shader_model >= 40)
		renderer_id = 0xa000; // D3D10
	else
		renderer_id = 0x9000; // D3D9

	pp.add_macro_definition("__RESHADE__", std::to_string(VERSION_MAJOR * 10000 + VERSION_MINOR * 100 + VERSION_REVISION));
	pp.add_macro_definition("__RESHADE_PERMUTATION__", "0");
	// Specialization constants are what performance mode is, so report it as on
	// when it was asked for. Otherwise an effect can be compiled with its
	// uniforms folded away while __RESHADE_PERFORMANCE_MODE__ still says 0.
	pp.add_macro_definition("__RESHADE_PERFORMANCE_MODE__", spec_constants ? "1" : "0");
	pp.add_macro_definition("__VENDOR__", "0");
	pp.add_macro_definition("__DEVICE__", "0");
	pp.add_macro_definition("__RENDERER__", std::to_string(renderer_id));
	pp.add_macro_definition("__APPLICATION__", "0");
	pp.add_macro_definition("BUFFER_WIDTH", buffer_width);
	pp.add_macro_definition("BUFFER_HEIGHT", buffer_height);
	pp.add_macro_definition("BUFFER_RCP_WIDTH", "(1.0 / BUFFER_WIDTH)");
	pp.add_macro_definition("BUFFER_RCP_HEIGHT", "(1.0 / BUFFER_HEIGHT)");
	pp.add_macro_definition("BUFFER_COLOR_SPACE", "1"); // reshade::api::color_space::srgb
	pp.add_macro_definition("BUFFER_COLOR_FORMAT", "28"); // reshade::api::format::r8g8b8a8_unorm
	pp.add_macro_definition("BUFFER_COLOR_BIT_DEPTH", "8");

	// Add some conversion macros for compatibility with older versions of ReShade.
	// Identical to the block in runtime.cpp; without it any effect still using the
	// pre-5.0 spelling of the offset and gather intrinsics fails to compile here
	// while compiling fine in ReShade itself.
	pp.append_string(
		"#define tex2Doffset(s, coords, offset) tex2D(s, coords, offset)\\n"
		"#define tex2Dlodoffset(s, coords, offset) tex2Dlod(s, coords, offset)\\n"
		"#define tex2Dgather(s, t, c) tex2Dgather##c(s, t)\\n"
		"#define tex2Dgatheroffset(s, t, o, c) tex2Dgather##c(s, t, o)\\n"
		"#define tex2Dgather0 tex2DgatherR\\n"
		"#define tex2Dgather1 tex2DgatherG\\n"
		"#define tex2Dgather2 tex2DgatherB\\n"
		"#define tex2Dgather3 tex2DgatherA\\n");

	if (!pp.append_file(source_file))
'''

# --- 2 and 3: options -----------------------------------------------------------

INCLUDE_OLD = '#include <iostream>\n'
INCLUDE_NEW = '#include <iostream>\n#include <algorithm>\n#include <atomic>\n#include <string>\n#include <thread>\n#include <vector>\n'

DECL_OLD = '\tconst char *assembly_file = nullptr;\n'
DECL_NEW = ('\tconst char *assembly_file = nullptr;\n'
            '\tbool list_entry_points_only = false;\n'
            '\tbool all_entry_points = false;\n'
            '\tstd::vector<std::string> entry_point_names;\n'
            '\tunsigned int jobs = std::thread::hardware_concurrency();\n')

ARG_OLD = '''			else if (0 == std::strcmp(arg, "-E"))
				entry_point_name = argv[++i];
'''
ARG_NEW = '''			else if (0 == std::strcmp(arg, "-E"))
				entry_point_names.push_back(entry_point_name = argv[++i]);
			else if (0 == std::strcmp(arg, "-j"))
				jobs = static_cast<unsigned int>(std::strtoul(argv[++i], nullptr, 10));
'''

FLAG_OLD = '\t\t\tif (0 == std::strcmp(arg, "-Zi"))\n'
FLAG_NEW = ('\t\t\tif (0 == std::strcmp(arg, "--all-entry-points"))\n'
            '\t\t\t\tall_entry_points = true;\n'
            '\t\t\telse if (0 == std::strcmp(arg, "--list-entry-points"))\n'
            '\t\t\t\tlist_entry_points_only = true;\n'
            '\t\t\telse if (0 == std::strcmp(arg, "-Zi"))\n')

USAGE_E_OLD = '  -E <name>                 Optional entry point name to assemble code for that specific entry point.\n'
USAGE_E_NEW = ('  -E <name>                 Optional entry point name to assemble code for that specific entry point.\n'
               '                            Can be repeated. With more than one, -Fo out.cso writes out.<name>.cso.\n'
               '  --all-entry-points        Assemble every entry point, as if each were passed with -E.\n'
               '  --list-entry-points       List the entry points in the effect and exit.\n'
               '  -j <count>                Entry points assembled in parallel (default: all CPU cores).\n')

# --list-entry-points needs neither an entry point nor an output file, and
# --all-entry-points satisfies --dxbc's need for -E.
VALIDATE_OLD = ('\tif (source_file == nullptr || (generate_glsl && (generate_dxbc || generate_hlsl)) '
                '|| (generate_dxbc && entry_point_name == nullptr) '
                '|| (output_file == nullptr && (!generate_hlsl && !generate_glsl)))\n')
VALIDATE_NEW = ('\tif (source_file == nullptr || (generate_glsl && (generate_dxbc || generate_hlsl)) '
                '|| (generate_dxbc && entry_point_name == nullptr && !list_entry_points_only && !all_entry_points) '
                '|| (output_file == nullptr && (!generate_hlsl && !generate_glsl) && !list_entry_points_only))\n')

ASSEMBLE_OLD = '''	std::basic_string<char> code, assembly, errors;
	if (entry_point_name != nullptr)
	{
		if (!parser.output()->assemble_code_for_entry_point(entry_point_name, code, assembly, errors))
		{
'''

ASSEMBLE_NEW = '''	const reshadefx::codegen *const backend = parser.output();

	// Entry point names are generated, and the spelling depends on the back end
	// and shader model, so a user cannot guess them. Always be ready to list them.
	const auto list_entry_points = [backend]() -> std::string {
		std::string list = "Available entry points:\\n";
		for (const std::pair<std::string, reshadefx::shader_type> &ep : backend->module().entry_points)
		{
			const char *kind =
				ep.second == reshadefx::shader_type::vertex ? "vertex" :
				ep.second == reshadefx::shader_type::pixel ? "pixel" :
				ep.second == reshadefx::shader_type::compute ? "compute" : "unknown";
			list += "  " + ep.first + " (" + kind + ")\\n";
		}
		return list;
	};
	const auto is_entry_point = [backend](const std::string &name) {
		return std::any_of(backend->module().entry_points.begin(), backend->module().entry_points.end(),
			[&name](const std::pair<std::string, reshadefx::shader_type> &ep) { return ep.first == name; });
	};
	const auto report = [&](const std::string &message) {
		if (error_file != nullptr)
			std::ofstream(error_file) << pp.errors() << parser.errors() << message;
		else
			std::cerr << pp.errors() << parser.errors() << message << std::endl;
	};

	if (list_entry_points_only)
	{
		std::cout << list_entry_points();
		return 0;
	}

	if (all_entry_points)
	{
		entry_point_names.clear();
		for (const std::pair<std::string, reshadefx::shader_type> &ep : backend->module().entry_points)
			entry_point_names.push_back(ep.first);
	}

	// Several entry points: the effect was parsed once above, now assemble them in
	// parallel. The back ends' assemble_code_for_entry_point() is const.
	if (all_entry_points || entry_point_names.size() > 1)
	{
		if (output_file == nullptr)
		{
			report("error: -Fo is required with more than one entry point");
			return 1;
		}

		// out.cso -> out.<entry point>.cso
		const auto path_for = [](const char *path, const std::string &name) {
			const std::string p = path;
			const size_t slash = p.find_last_of("/\\\\");
			const size_t dot = p.find_last_of('.');
			if (dot == std::string::npos || (slash != std::string::npos && dot < slash))
				return p + '.' + name;
			return p.substr(0, dot) + '.' + name + p.substr(dot);
		};

		struct result { bool ok = false; std::string code, assembly, errors; };
		std::vector<result> results(entry_point_names.size());
		std::atomic<size_t> next_index(0);
		const auto work = [&]() {
			for (size_t k; (k = next_index++) < entry_point_names.size();)
				results[k].ok = backend->assemble_code_for_entry_point(entry_point_names[k], results[k].code, results[k].assembly, results[k].errors);
		};
		std::vector<std::thread> threads;
		for (unsigned int t = 1; t < std::min<size_t>(std::max(jobs, 1u), entry_point_names.size()); ++t)
			threads.emplace_back(work);
		work();
		for (std::thread &thread : threads)
			thread.join();

		std::string all_errors;
		bool unknown = false;
		for (size_t k = 0; k < entry_point_names.size(); ++k)
		{
			const std::string &name = entry_point_names[k];
			const result &r = results[k];
			if (!r.ok)
			{
				all_errors += r.errors;
				if (!is_entry_point(name))
				{
					all_errors += "error: no entry point named '" + name + "'\\n";
					unknown = true;
				}
				else if (r.errors.empty())
				{
					all_errors += "error: entry point '" + name + "' failed to compile\\n";
				}
				continue;
			}
			std::ofstream(path_for(output_file, name), std::ios::binary).write(r.code.data(), r.code.size());
			if (assembly_file != nullptr && !r.assembly.empty())
				std::ofstream(path_for(assembly_file, name), std::ios::binary).write(r.assembly.data(), r.assembly.size());
		}
		if (!all_errors.empty())
		{
			report(all_errors + (unknown ? list_entry_points() : std::string()));
			return 2;
		}
		return 0;
	}

	std::basic_string<char> code, assembly, errors;
	if (entry_point_name != nullptr)
	{
		if (!backend->assemble_code_for_entry_point(entry_point_name, code, assembly, errors))
		{
			// Without this, an unknown -E name fails printing nothing at all.
			if (!is_entry_point(entry_point_name))
				errors += std::string("error: no entry point named '") + entry_point_name + "'\\n" + list_entry_points();
'''

EDITS = [
    (ENV_OLD, ENV_NEW, "fixed preprocessor environment"),
    (INCLUDE_OLD, INCLUDE_NEW, "included <algorithm>, <atomic>, <string>, <thread>, <vector>"),
    (DECL_OLD, DECL_NEW, "added entry point option state"),
    (ARG_OLD, ARG_NEW, "made -E repeatable, added -j"),
    (FLAG_OLD, FLAG_NEW, "added --all-entry-points and --list-entry-points"),
    (USAGE_E_OLD, USAGE_E_NEW, "documented the new options"),
    (VALIDATE_OLD, VALIDATE_NEW, "let --list-entry-points / --all-entry-points satisfy -E / -Fo"),
    (ASSEMBLE_OLD, ASSEMBLE_NEW, "named unknown entry points, assemble several from one parse, in parallel"),
]


def main():
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    path = root / "tools" / "fxc.cpp"
    text = path.read_text().replace('\r\n', '\n')

    if "tex2Doffset" in text:
        print(f"{path}: already patched, nothing to do")
        return 0
    for old, new, what in EDITS:
        if text.count(old) != 1:
            print(f"{path}: could not apply ({what}) -- fxc.cpp has changed and "
                  f"this patch needs updating", file=sys.stderr)
            return 1
        text = text.replace(old, new, 1)
        print(f"{path}: {what}")

    path.write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
