# nix/analysis/coccinelle.nix
#
# Coccinelle with FRR's own semantic patches (tools/coccinelle/*.cocci).
# These encode project-specific rules (e.g. use XFREE/XCALLOC, stream API
# misuse, json leak patterns). Run in report mode: each patch prints the
# diff it *would* apply; nothing is changed. A non-empty diff hunk counts
# as one finding.
{
  pkgs,
  mkSourceReport,
  roots,
}:

let
  runner = pkgs.writeShellApplication {
    name = "run-coccinelle-analysis";
    runtimeInputs = with pkgs; [
      coccinelle
      coreutils
      findutils
      gnugrep
    ];
    text = ''
      source_dir="$1"
      output_dir="$2"

      echo "=== coccinelle Analysis (tools/coccinelle) ==="

      # spatch wants a writable cache dir.
      export HOME="$TMPDIR"
      : > "$output_dir/report.txt"
      total=0
      for cocci in "$source_dir"/tools/coccinelle/*.cocci; do
        name=$(basename "$cocci" .cocci)
        log="$output_dir/$name.diff"
        for d in ${builtins.concatStringsSep " " roots.dirs}; do
          # --timeout: some rule/file pairs (int_to_bool_function on bgpd)
          # run for over an hour; skip those files instead of hanging.
          spatch --very-quiet --timeout 120 \
            --macro-file "$source_dir/tools/cocci.h" \
            -I "$source_dir" -I "$source_dir/include" -I "$source_dir/lib" \
            --sp-file "$cocci" --dir "$source_dir/$d" \
            -j "$(nproc)" 2>/dev/null || true
        done > "$log"
        hunks=$(grep -c '^@@' "$log" || true)
        hunks=''${hunks:-0}
        total=$((total + hunks))
        echo "$name: $hunks" >> "$output_dir/summary.txt"
        if [ "$hunks" -gt 0 ]; then
          { echo "=== $name ($hunks) ==="; cat "$log"; echo; } >> "$output_dir/report.txt"
        else
          rm -f "$log"
        fi
      done
      echo "$total" > "$output_dir/count.txt"
    '';
  };
in
mkSourceReport "coccinelle" runner
