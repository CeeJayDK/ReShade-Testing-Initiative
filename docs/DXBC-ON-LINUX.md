# reshadefx-dxbc

A working `--dxbc` target for ReShadeFXC on Linux, plus the fixes the tool needs
to be trustworthy, plus DX11 instruction statistics.

crosire's `source/effect_codegen_dxbc.cpp` calls `D3DCompile()`, so upstream's
`--dxbc` exists only on Windows and only with Microsoft's redistributable.
`effect_codegen_dxbc_vkd3d.cpp` provides the same `parser::set_codegen_dxbc()` symbol
on top of vkd3d-shader, which compiles HLSL to DXBC natively. Drop it in place of
the original and `--dxbc` works.

## Results on the SweetFX + reshade-shaders corpus (33 effects, 77 entry points)

| target | effects | entry points |
|---|---|---|
| SM 4.0 (DX10) | 33 / 33 | **77 / 77** |
| SM 4.1 (DX10.1) | 33 / 33 | **77 / 77** |
| SM 5.0 (DX11) | 33 / 33 | **77 / 77** |
| SM 5.1 (DX12) | 33 / 33 | **77 / 77** |
| SM 5.0, performance mode | 33 / 33 | **77 / 77** |
| SM 3.0 (DX9) | 0 / 33 | 36 / 77 — vertex shaders only |

DX11 — the target that matters most — is complete. DX9 is blocked by a single
vkd3d limitation, described below.

LumaSharpen at its defaults, compiled to real DX11 bytecode:

```
$ fxstat --dxbc --shader-model 50 -I reshade-shaders/Shaders LumaSharpen.fx

ENTRY POINT                  STAGE       TEX    ALU    MOV    MEM   FLOW   TOTAL
----------------------------------------------------------------------------------
F__PostProcessVS             vertex        0      6      8      0      1      15
                                                              (vs_5_0, 2 temp registers)
F__LumaSharpenPass           pixel         5     13      4      0      1      23
                                                              (ps_5_0, 3 temp registers)
```

and the same shader with performance mode off:

```
F__LumaSharpenPass           pixel        15     58     35      0      9     117
                                                              (ps_5_0, 6 temp registers)
```

5 texture fetches and no branches, against 15 fetches, 9 flow instructions and
117 total. That 117 is probably the number you remember.

## Layout

```
tools/
  build-vkd3d-shader.sh    build libvkd3d-shader.a natively on Linux
  idl2h.py                 extract the C parts of a Windows .idl (no widl needed)
  fxc-fix.py               the tools/fxc.cpp fixes (see docs/upstream/reshade-fxc.md)
cli/
  effect_codegen_dxbc_vkd3d.cpp   the DXBC back end
  coverage.cpp                    corpus coverage measurement
fxstat/                    instruction statistics; --dxbc and --spirv back ends
```

## Building

```
./build_reshade_testing_initiative.sh --cli-fixed   # fetches everything it needs
./bin/reshadefx_cli_fixed --dxbc --shader-model 50 --list-entry-points \
    -I path/to/reshade-shaders/Shaders MyShader.fx
```

`reshadefx_cli_fixed` is the vkd3d-backed compiler. Crosire's unmodified tool
is no longer built: it lags the runtime's compiler setup.

Needs `gcc`/`g++`, `cmake`, `bison`, `flex`, `python3`, `git`. No Wine, no
Microsoft redistributable, no Vulkan SDK.

fxstat and `reshadefx_coverage` are built the same way (`--fxstat`,
`--coverage`, or no flag for everything), and both link the same vkd3d build,
cached in `.deps/vkd3d`.

## How the vkd3d build works, and why it is odd

vkd3d upstream lives on Codeberg. This builds it from **Wine's vendored copy**
(`libs/vkd3d` in the Wine tree) instead, for two reasons: the Wine GitHub mirror
can be fetched sparsely, and Wine tracks vkd3d closely — far newer than any
packaged vkd3d (Ubuntu 24.04 ships 1.2, from 2020, which has essentially no HLSL
compiler).

The Wine commit is pinned (`WINE_REF` in `tools/build-vkd3d-shader.sh`, the same
commit `shaderlab/build_runtime.sh` uses), because every DXBC count depends on
the vkd3d revision. Against the pinned commit a `patches/vkd3d` patch that does
not apply fails the build. To move to a newer vkd3d, change `WINE_REF` and re-run
the tests; the build notices the change and rebuilds vkd3d.

The cost is that Wine's copy is edited for building inside the Wine tree: it
includes `windows.h`, `<wine/list.h>`, `d3dcommon.h` and `d3dx9shader.h` and
expects Wine's own headers to satisfy them, where upstream ships
`vkd3d_windows.h` and IDL files. `build-vkd3d-shader.sh` puts equivalents in
those slots. The only piece taken from upstream is `vkd3d_windows.h`, which
changes very rarely.

**`-Werror=implicit-function-declaration` is not optional here.** `strtof_l()`
is a GNU extension; without `_GNU_SOURCE` it is declared implicitly, returns
`int`, and **every float literal in every shader silently parses as garbage** —
under `-w`, in complete silence. The first build made it all the way to
`c.rgb * 2.0 - 1.0` compiling as `mul r1.xyz, r1.xyzx, l(0,0,0,0)` before this
was caught. If you change the flags, keep that one.

## Known limitations

**DX9 / shader model 3 does not work.** All 41 pixel shader failures are the
same vkd3d error:

```
E5002: Static variables cannot have both numeric and resource components.
```

ReShade's SM3 output bundles a sampler with its pixel size in a struct:

```hlsl
struct __sampler2D { sampler2D s; float2 pixelsize; };
static const __sampler2D V__ReShade__BackBuffer = { __V__ReShade__BackBuffer_s, float2(COLOR_PIXEL_SIZE) };
```

D3DCompiler accepts this; vkd3d-shader has not implemented splitting such a
static into its resource and numeric halves. Vertex shaders, which do not sample,
compile fine. This is worth reporting to the vkd3d project — it is a small,
well-defined gap, and ReShade is not doing anything exotic.

**`[fastopt]` is handed to vkd3d as `[loop]`.** ReShade's HLSL generator marks
every `[loop]` loop `[fastopt]` at shader model 4+, and vkd3d aborts on that
attribute (`E5017`, `docs/upstream/vkd3d/ISSUE-fastopt.md`). To D3DCompiler it
means `[loop]` plus a faster, less thorough compile, so it is rewritten in the
HLSL passed to vkd3d (`cli/vkd3d_hlsl_fixups.hpp`, used by both the CLI back end
and fxstat). This
fixed 21 of the 25 effects that failed `--dxbc` in a 133-effect corpus, and
changed nothing in the ones that already compiled. `--hlsl` output still says
`[fastopt]`, as ReShade's does.

**`isnan(x)` is handed to vkd3d as `(x != x)`.** vkd3d has no `isnan`
(`docs/upstream/vkd3d/ISSUE-isnan.md`). Under IEEE rules NaN is the only value
not equal to itself, so the two are the same, per component for vectors too.
Same place, same rule: only vkd3d's input changes. Fixed 3 more (Fubax
PerfectPerspective).

**Integer division by a constant zero is a warning, not an error.** vkd3d
refused to compile legacy `DOF.fx`: while unrolling a loop it folds a guarded
`n % cycle` with `cycle == 0` in a branch that is dead anyway, and treated that
as an error. D3DCompiler only warns. `patches/vkd3d/fold-division-by-zero.patch`
makes vkd3d warn and leave the division alone (report:
`docs/upstream/vkd3d/ISSUE-divzero.md`). With these three, all 133 effects in
the corpus compile to DXBC, and every effect that compiled before is
byte-identical.

**`isinf(x)` is handed to vkd3d as `(abs(x) > 3.40282347e+38)`.** vkd3d lowers
`isinf` only in the entry point, so in any function it calls (where ReShade
effects usually put it) it aborts with `E5017`, and at shader model 3 it fails
everywhere (`docs/upstream/vkd3d/ISSUE-isinf.md`). Only plus or minus infinity
is larger in magnitude than the largest finite float, and NaN compares false,
so this is `isinf` for every value.

**`reversebits(x)` is handed to vkd3d as a call to a bit-swap helper.** vkd3d
has no `reversebits` (`docs/upstream/vkd3d/ISSUE-reversebits.md`). The helper,
defined ahead of the shader, is the parallel swap ReShade itself uses below
shader model 5, so instruction counts for such shaders are a little higher
than D3DCompiler's single `bfrev`. `cli/tests/vkd3d_fixups.fx` exercises every
rewrite and runs in CI.

**Optimization levels are not equivalent.** vkd3d-shader has no counterpart to
`D3DCOMPILE_OPTIMIZATION_LEVEL*`. The `optimization_level` argument is accepted
for signature compatibility and only honours `#pragma reshade skipoptimization`.
Counts from this back end will not match FXC's exactly, so do not compare a
vkd3d number against an FXC number — compare vkd3d against vkd3d, and pin the
vkd3d revision.

**DXBC is a virtual ISA.** No register allocation, no scheduling, no VMEM/VALU
distinction. These counts are the right answer to "did performance mode do its
job, and did this edit make the shader smaller". They are not a cost model. For
cost, feed the SPIR-V that `fxstat --spirv --dump` writes to `rga -s vk-offline`.

## The fxc.cpp fixes

`tools/fxc-fix.py` applied six fixes to crosire's 6.8 `tools/fxc.cpp`; ReShade 6.9
made 2, 3 and 5 itself, and the script now applies the rest to 6.9; the
accompanying `docs/upstream/reshade-fxc.md` covers the first four in detail. Summary:

1. Missing backwards-compatibility macros (`tex2Doffset` and friends) — hard
   failure on CAS.fx and SMAA.fx.
2. Missing runtime macros — `BUFFER_COLOR_BIT_DEPTH` is a hard failure;
   `__RENDERER__` is worse, silently selecting the wrong branch in any effect
   that tests it.
3. `--invert-y` passed in the wrong argument position, so it does not invert Y
   and does silently enable real 16-bit types.
4. `--spirv` without `-E` writes a zero-byte file and exits 0.
5. `-E <unknown name>` exits 1 printing nothing at all. Entry point names are
   generated and spelled differently per back end — the HLSL back end keeps the
   `F` prefix at shader model 4+, SPIR-V and SM3 rename to `E` — so they are
   unguessable. Now they are listed, and `--list-entry-points` exists.
6. The disassembly listing the back ends produce was computed and discarded.
   Now written with `-Fc`, matching FXC's spelling.

## Testing

```
fxstat/test/run_tests.sh                   # needs ../SweetFX and ../reshade-shaders
./bin/reshadefx_coverage \
    -I path/to/reshade-shaders/Shaders --sm 50 --sm 40 --sm 30 *.fx
```
