"""Tests for Phase 6: C++ source_patcher hardening (BOM, CRLF/LF, raw strings, scopes, ambiguity)."""

from __future__ import annotations

import pytest

from installer.core.source_patcher import inject_eufi_into_source, strip_eufi_from_source


@pytest.mark.unit
def test_utf8_bom_preserved_at_index_zero() -> None:
    src = "\ufeffvoid setup() {\n    Serial.begin(115200);\n}\nvoid loop() {\n}\n"
    patched, warnings = inject_eufi_into_source(src)
    assert warnings == []
    assert patched.startswith("\ufeff#include <EufiFramework.h>")
    assert strip_eufi_from_source(patched) == src


@pytest.mark.unit
def test_crlf_and_lf_line_endings_preserved_and_roundtrip() -> None:
    src_crlf = "#include <Arduino.h>\r\n\r\nvoid setup() {\r\n    Serial.begin(115200);\r\n}\r\n\r\nvoid loop() {\r\n}\r\n"
    patched, warnings = inject_eufi_into_source(src_crlf)
    assert warnings == []
    # Every line ending in patched must remain CRLF (no lone LF)
    assert "\r\n" in patched
    assert "\n" not in patched.replace("\r\n", "")
    assert strip_eufi_from_source(patched) == src_crlf


@pytest.mark.unit
def test_cpp11_raw_string_literals_with_braces_and_fake_setup_are_ignored() -> None:
    src = """#include <Arduino.h>

const char* HTML = R"rawliteral(
  <script>
    // fake C++ inside raw string!
    void setup() { eufi.begin(); }
    function brokenBrace() { { {
  </script>
)rawliteral";

void setup() {
    Serial.begin(115200);
}

void loop() {
}
"""
    patched, warnings = inject_eufi_into_source(src)
    assert warnings == []
    assert "    eufi.begin(); // [eufi-managed]" in patched
    assert "    eufi.loop(); // [eufi-managed]" in patched
    # Idempotent on second run
    patched2, warnings2 = inject_eufi_into_source(patched)
    assert warnings2 == []
    assert patched2 == patched
    # Exact roundtrip
    assert strip_eufi_from_source(patched) == src


@pytest.mark.unit
def test_string_literal_mentioning_eufi_begin_does_not_skip_real_injection() -> None:
    src = """#include <Arduino.h>
void setup() {
    Serial.println("Remember to call eufi.begin();");
}
void loop() {
    Serial.println("eufi.loop();");
}
"""
    patched, warnings = inject_eufi_into_source(src)
    assert warnings == []
    assert "eufi.begin(); // [eufi-managed]" in patched
    assert "eufi.loop(); // [eufi-managed]" in patched


@pytest.mark.unit
def test_class_and_namespace_methods_named_setup_or_loop_are_not_patched() -> None:
    src = """#include <Arduino.h>

namespace sensors {
    void setup() {
        // helper setup inside namespace
    }
}

class Driver {
public:
    void loop() {
        // helper loop inside class
    }
};

void setup() {
    Serial.begin(115200);
}

void loop() {
}
"""
    patched, warnings = inject_eufi_into_source(src)
    assert warnings == []
    assert patched.count("eufi.begin(); // [eufi-managed]") == 1
    assert patched.count("eufi.loop(); // [eufi-managed]") == 1
    # Verify namespace/class bodies were untouched
    ns_idx = patched.index("namespace sensors")
    global_setup_idx = patched.index("Serial.begin(115200);")
    begin_idx = patched.index("eufi.begin(); // [eufi-managed]")
    assert begin_idx > global_setup_idx > ns_idx


@pytest.mark.unit
def test_ambiguous_multiple_top_level_setup_and_loop_warns_without_guessing() -> None:
    src = """#include <Arduino.h>

#ifdef MODE_A
void setup() {
    Serial.begin(115200);
}
void loop() {}
#else
void setup() {
    Serial.begin(9600);
}
void loop() {}
#endif
"""
    patched, warnings = inject_eufi_into_source(src)
    assert any("PATCH_AMBIGUOUS" in w and "setup" in w for w in warnings)
    assert any("PATCH_AMBIGUOUS" in w and "loop" in w for w in warnings)
    assert "eufi.begin();" not in patched
    assert "eufi.loop();" not in patched
    # Include itself is unambiguous and still safely injected
    assert "#include <EufiFramework.h> // [eufi-managed]" in patched
