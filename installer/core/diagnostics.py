"""Compatibility, OTA, networking/NAT, and project health diagnostics."""

from __future__ import annotations

from pathlib import Path

from installer.core.file_lock import check_file_writable
from installer.core.journal import find_incomplete_operations
from installer.core.partitions import analyze_partitions
from installer.core.platformio_runner import find_pio_executable
from installer.models.project import DiagnosticItem, DiagnosticReport, EnvironmentInfo, ProjectInfo

SUPPORTED_ESP32_FAMILIES = {"esp32", "esp32s2", "esp32s3", "esp32c3", "esp32c6"}
OTA_COMPATIBLE_PARTITIONS = {
    "default.csv",
    "min_spiffs.csv",
    "minimal.csv",
    "default_8mb.csv",
    "default_16mb.csv",
    "rainmaker.csv",
}
NON_OTA_PARTITIONS = {"huge_app.csv", "no_ota.csv", "noota_3g.csv", "noota_ffat.csv"}


def _get_selected_env(project: ProjectInfo) -> EnvironmentInfo | None:
    for env in project.environments:
        if env.name == project.selected_env:
            return env
    return project.environments[0] if project.environments else None


def diagnose_project(project: ProjectInfo) -> DiagnosticReport:
    """Run compatibility, toolchain, OTA, network/NAT, and structure diagnostics."""
    items: list[DiagnosticItem] = []
    compatible = True
    capabilities: dict[str, object] = {
        "supported_platform": False,
        "supported_framework": False,
        "ota_supported": False,
        "nvs_supported": False,
        "littlefs_supported": False,
        "ap_sta_supported": False,
        "nat_routing_enabled": False,
        "pio_cli_available": False,
        "pio_cli_path": "",
    }

    # 1. Project type detection
    if project.project_type == "platformio":
        items.append(
            DiagnosticItem(
                code="PROJ_PIO_OK",
                severity="ok",
                category="structure",
                title="PlatformIO project detected",
                message=f"Found platformio.ini with {len(project.environments)} environment(s). Active: '{project.selected_env or 'none'}'.",
            )
        )
    elif project.project_type == "arduino":
        compatible = False
        items.append(
            DiagnosticItem(
                code="PROJ_ARDUINO_LIMITED",
                severity="warning",
                category="structure",
                title="Arduino IDE sketch detected (.ino)",
                message="Initial automated installation targets PlatformIO ESP32 projects (platformio.ini).",
                recommendation="Convert to PlatformIO or add a platformio.ini file for automated dependency management and test builds.",
            )
        )
    else:
        compatible = False
        items.append(
            DiagnosticItem(
                code="PROJ_UNKNOWN",
                severity="error",
                category="structure",
                title="Unrecognized embedded project",
                message="No platformio.ini or Arduino .ino file found in the selected folder.",
                recommendation="Select the root directory of an existing PlatformIO ESP32 project.",
            )
        )

    env = _get_selected_env(project)
    if project.project_type == "platformio" and env is None:
        compatible = False
        items.append(
            DiagnosticItem(
                code="PIO_NO_ENV",
                severity="error",
                category="structure",
                title="No [env:*] sections in platformio.ini",
                message="platformio.ini does not define any target build environment.",
                recommendation="Add at least one [env:esp32dev] section specifying platform, board, and framework.",
            )
        )

    # 1b. Partial PlatformIO config warning (unresolved variables / extra_configs)
    if project.config_resolution == "partial":
        items.append(
            DiagnosticItem(
                code="PIO_CONFIG_PARTIAL",
                severity="warning",
                category="structure",
                title="Diagnóstico parcial da configuração PlatformIO",
                message=" ".join(project.config_warnings)
                or "Algumas variáveis ou extra_configs do platformio.ini não puderam ser resolvidas sem o PlatformIO CLI.",
                recommendation="Instale/configure o PlatformIO CLI ou verifique as variáveis do ambiente selecionado.",
            )
        )

    # 1c. Board identification origin & confidence (Phase 2B Gate)
    if project.project_type == "platformio" and env is not None:
        if project.board_detection_confidence == "high":
            items.append(
                DiagnosticItem(
                    code="BOARD_DETECTION_HIGH",
                    severity="ok",
                    category="compatibility",
                    title="Placa identificada por Board ID oficial (confiança alta)",
                    message=f"Board ID '{project.detected_board}' → família '{project.board_family}' (origem: {project.board_detection_source}, flash: {project.detected_flash_mb or 'desconhecida'} MB).",
                )
            )
        elif project.board_detection_confidence == "low":
            items.append(
                DiagnosticItem(
                    code="BOARD_DETECTION_HEURISTIC",
                    severity="info",
                    category="compatibility",
                    title="Placa identificada por heurística de nome (confiança baixa)",
                    message=f"Board '{project.detected_board}' não está no registro oficial; família inferida como '{project.board_family}'.",
                    recommendation="Verifique flash física e capacidades da placa antes de instalar módulos sensíveis.",
                )
            )
        else:
            items.append(
                DiagnosticItem(
                    code="BOARD_DETECTION_UNKNOWN",
                    severity="warning",
                    category="compatibility",
                    title="Placa não identificada (família desconhecida)",
                    message=f"Não foi possível identificar a família do chip para board '{project.detected_board or 'vazio'}'.",
                    recommendation="Use um Board ID oficial do PlatformIO ou revise compatibilidade por módulo antes de instalar.",
                )
            )

    # 2. Platform & board family check
    platform_lower = project.detected_platform.lower()
    is_pioarduino = "pioarduino" in platform_lower
    if project.board_family == "esp8266" or "espressif8266" in platform_lower:
        compatible = False
        capabilities["nvs_supported"] = False
        capabilities["ble_supported"] = False
        capabilities["nat_routing_enabled"] = False
        items.append(
            DiagnosticItem(
                code="PLAT_ESP8266_LIMITED",
                severity="error",
                category="compatibility",
                title="Perfil ESP8266 detectado (incompatível com módulos exclusivos ESP32)",
                message=f"Board '{project.detected_board}' usa ESP8266, que não possui NVS, BLE nem APIs nativas do ESP32 exigidas pela v1.0.",
                recommendation="Selecione um projeto ESP32 (esp32dev, ESP32-S2, ESP32-S3 ou ESP32-C3).",
            )
        )
    elif "espressif32" in platform_lower or is_pioarduino or project.board_family in SUPPORTED_ESP32_FAMILIES:
        capabilities["supported_platform"] = True
        capabilities["nvs_supported"] = True
        capabilities["littlefs_supported"] = True
        capabilities["ap_sta_supported"] = True
        items.append(
            DiagnosticItem(
                code="PLAT_ESP32_OK",
                severity="ok",
                category="compatibility",
                title="ESP32 platform supported",
                message=f"Board '{project.detected_board or 'generic'}' (family: {project.board_family}) on '{project.detected_platform or 'espressif32'}' is supported.",
            )
        )
    elif project.project_type == "platformio":
        compatible = False
        items.append(
            DiagnosticItem(
                code="PLAT_UNSUPPORTED",
                severity="error",
                category="compatibility",
                title="Unsupported platform/board",
                message=f"Platform '{project.detected_platform}' / board '{project.detected_board}' is outside the v1.0 ESP32 support matrix.",
                recommendation="Use an espressif32 board/platform (e.g., platform = espressif32, board = esp32dev).",
            )
        )

    # 3. Framework check
    frameworks = [f.strip().lower() for f in project.detected_framework.split(",") if f.strip()]
    if "arduino" in frameworks:
        capabilities["supported_framework"] = True
        items.append(
            DiagnosticItem(
                code="FW_ARDUINO_OK",
                severity="ok",
                category="compatibility",
                title="Arduino framework supported",
                message="Arduino framework for ESP32 detected.",
            )
        )
    elif project.project_type == "platformio":
        compatible = False
        items.append(
            DiagnosticItem(
                code="FW_UNSUPPORTED",
                severity="error",
                category="compatibility",
                title="Unsupported firmware framework",
                message=f"Detected framework '{project.detected_framework or 'none'}'. v1.0 supports 'arduino'.",
                recommendation="Set 'framework = arduino' in your platformio.ini environment.",
            )
        )

    # 4. OTA partition check (real CSV parsing + built-in metadata, never blacklist-only)
    if env is not None and capabilities["supported_platform"]:
        part_analysis = analyze_partitions(
            Path(project.root_path),
            env.board_build_partitions,
            flash_mb=project.detected_flash_mb,
        )
        capabilities["ota_supported"] = part_analysis.ota_supported
        capabilities["ota_partition_status"] = part_analysis.status
        capabilities["app_partition_kb"] = part_analysis.app_partition_kb

        if part_analysis.status == "compatible":
            slot_info = (
                f"{part_analysis.ota_app_slots} slots OTA, {part_analysis.app_partition_kb} KB/slot"
                if part_analysis.app_partition_kb
                else f"{part_analysis.ota_app_slots} slots OTA"
            )
            part_note = (
                f"Tabela '{part_analysis.partition_spec}' ({part_analysis.source}): otadata + {slot_info}."
                if part_analysis.partition_spec
                else f"Esquema padrão ({slot_info})."
            )
            items.append(
                DiagnosticItem(
                    code="OTA_READY",
                    severity="ok",
                    category="ota",
                    title="OTA partitions compatible",
                    message=part_note,
                )
            )
        elif part_analysis.status == "incompatible":
            err_code = part_analysis.error_code or "OTA_PARTITION_INCOMPATIBLE"
            title_map = {
                "OTA_PARTITION_MALFORMED": "Tabela de partições CSV inválida/malformada",
                "OTA_PARTITION_OVERLAP": "Sobreposição detectada na tabela de partições",
                "OTA_PARTITION_INCOMPATIBLE": "Tabela de partições incompatível com OTA",
            }
            items.append(
                DiagnosticItem(
                    code=err_code,
                    severity="warning",
                    category="ota",
                    title=title_map.get(err_code, "Tabela de partições incompatível com OTA"),
                    message=" ".join(part_analysis.issues)
                    or f"board_build.partitions='{env.board_build_partitions}' não fornece otadata + 2 slots OTA.",
                    recommendation="Use 'default.csv', 'min_spiffs.csv' ou um CSV customizado válido com otadata, ota_0 e ota_1.",
                )
            )
        else:
            err_code = part_analysis.error_code or "OTA_PARTITION_UNKNOWN"
            items.append(
                DiagnosticItem(
                    code=err_code,
                    severity="warning",
                    category="ota",
                    title="Partição OTA não verificável (estado desconhecido)",
                    message=" ".join(part_analysis.issues)
                    or f"Não foi possível confirmar slots OTA para '{env.board_build_partitions or 'padrão'}'.",
                    recommendation="Defina um CSV de partições válido dentro do projeto ou uma tabela padrão conhecida.",
                )
            )

    # 5. Connectivity & NAT routing transparency (PRD §7)
    if capabilities["ap_sta_supported"]:
        has_napt_flag = is_pioarduino
        if env and not has_napt_flag:
            joined_flags = " ".join(env.build_flags)
            if "IP_NAPT" in joined_flags or "LWIP_IPV4_NAPT" in joined_flags:
                has_napt_flag = True
        capabilities["nat_routing_enabled"] = has_napt_flag
        if is_pioarduino:
            items.append(
                DiagnosticItem(
                    code="NET_NAT_PIOARDUINO_OK",
                    severity="ok",
                    category="network",
                    title="Arduino-ESP32 3.x (pioarduino) — Internet Routing (NAT) suportado",
                    message="O SDK pioarduino inclui lwIP IP_NAPT nativamente para compartilhar internet entre STA e AP.",
                )
            )
        elif has_napt_flag:
            items.append(
                DiagnosticItem(
                    code="NET_NAT_FLAG_PRESENT",
                    severity="info",
                    category="network",
                    title="lwIP NAPT flag detected",
                    message="Build flags reference IP_NAPT. Verify your ESP-IDF/Arduino core supports NAPT forwarding.",
                )
            )
        else:
            items.append(
                DiagnosticItem(
                    code="NET_AP_STA_NO_NAT",
                    severity="info",
                    category="network",
                    title="AP+STA supported (NAT/internet sharing optional)",
                    message="STA, AP, and AP+STA modes work natively on ESP32, but AP+STA alone does not route internet traffic between interfaces.",
                    recommendation="Para compartilhar internet, selecione o módulo opcional 'Internet Routing (NAT)' no catálogo — o Installer pode atualizar o SDK para Arduino-ESP32 3.x automaticamente.",
                )
            )

    # 6. Main source presence
    if not project.has_main_source:
        items.append(
            DiagnosticItem(
                code="SRC_NO_MAIN",
                severity="warning",
                category="structure",
                title="No main source file detected",
                message=f"Could not locate main.cpp inside '{project.src_dir}/'.",
                recommendation="EUFI installs into lib/eufi/ and never overwrites your src/ code; add eufi.begin() and eufi.loop() to your entry file.",
            )
        )

    # 7. Check for potential web server / port 80 conflicts in existing sources
    root = Path(project.root_path)
    existing_webserver_hits: list[str] = []
    for rel in project.source_files[:50]:
        fpath = root / rel
        try:
            text = fpath.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "WebServer " in text or "AsyncWebServer " in text:
            existing_webserver_hits.append(rel)
    if existing_webserver_hits:
        items.append(
            DiagnosticItem(
                code="CONFLICT_WEBSERVER",
                severity="warning",
                category="conflict",
                title="Existing HTTP server detected in user code",
                message=f"Found WebServer/AsyncWebServer references in: {', '.join(existing_webserver_hits)}.",
                recommendation="Configure EUFI HTTP port (e.g., 8080) or delegate routes to EUFI to avoid port 80 collisions.",
            )
        )

    # 7b. Pre-flight check: verify platformio.ini and main source are not locked/read-only
    locked_files: list[str] = []
    for rel_check in [project.config_file, project.main_source_path]:
        if not rel_check:
            continue
        target_file = root / rel_check
        if target_file.is_file():
            ok_w, reason_w = check_file_writable(target_file)
            if not ok_w:
                locked_files.append(f"{rel_check} ({reason_w})")
    if locked_files:
        items.append(
            DiagnosticItem(
                code="FILE_LOCKED_OR_READONLY",
                severity="warning",
                category="conflict",
                title="Arquivo aberto ou bloqueado para escrita",
                message="; ".join(locked_files),
                recommendation="Feche o arquivo no editor/programa que está mantendo lock exclusivo antes de iniciar a instalação.",
            )
        )

    # 7c. Inform user when existing EUFI modules are already installed (incremental mode)
    if project.installed_modules:
        items.append(
            DiagnosticItem(
                code="EUFI_INCREMENTAL_READY",
                severity="info",
                category="structure",
                title=f"Projeto já possui {len(project.installed_modules)} módulo(s) EUFI instalado(s)",
                message=f"Módulos detectados: {', '.join(project.installed_modules)}.",
                recommendation="Você pode selecionar novos módulos para adicionar de forma incremental sem perder os já instalados.",
            )
        )

    # 7d. Detect incomplete/interrupted operations from .eufi/operations/ journal
    incomplete_ops = find_incomplete_operations(root)
    if incomplete_ops:
        latest_inc = incomplete_ops[0]
        bk_hint = f" (backup: '{latest_inc.backup_id}')" if latest_inc.backup_id else ""
        items.append(
            DiagnosticItem(
                code="OP_INCOMPLETE_DETECTED",
                severity="warning",
                category="structure",
                title=f"Operação anterior interrompida detectada ({len(incomplete_ops)})",
                message=f"Operação '{latest_inc.operation_id}' ({latest_inc.operation}) parou na etapa '{latest_inc.stage}'{bk_hint}.",
                recommendation="Restaure o backup pré-operação ou verifique os arquivos do projeto antes de iniciar uma nova instalação.",
            )
        )

    # 8. Security posture reminder (PRD §8)
    items.append(
        DiagnosticItem(
            code="SEC_PROVISIONING_POLICY",
            severity="info",
            category="security",
            title="Zero-default-password provisioning active",
            message="EUFI never writes hardcoded credentials or default passwords. Devices require first-boot provisioning and use NVS salted SHA-256 hashes.",
        )
    )

    # 9. PlatformIO CLI availability
    pio_path = find_pio_executable()
    if pio_path:
        capabilities["pio_cli_available"] = True
        capabilities["pio_cli_path"] = pio_path
        items.append(
            DiagnosticItem(
                code="PIO_CLI_OK",
                severity="ok",
                category="toolchain",
                title="PlatformIO CLI available",
                message=f"Detected PlatformIO CLI at '{pio_path}'. Automated test compilation is available.",
            )
        )
    else:
        items.append(
            DiagnosticItem(
                code="PIO_CLI_MISSING",
                severity="info",
                category="toolchain",
                title="PlatformIO CLI not found on PATH",
                message="Module installation works without PlatformIO CLI, but post-install compile testing will be skipped.",
                recommendation="Install PlatformIO Core (`pip install platformio` or VS Code PlatformIO IDE) to enable compile verification.",
            )
        )

    return DiagnosticReport(
        project=project,
        compatible=compatible,
        items=items,
        capabilities=capabilities,
    )
