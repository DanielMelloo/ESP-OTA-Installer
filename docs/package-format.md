# Especificação de Pacotes de Módulos EUFI (`manifest.json`)

Cada módulo instalável reside em `packages/<slug>/` contendo um `manifest.json`, arquivos de código-fonte e documentação.

## Estrutura de `manifest.json`

```json
{
  "id": "eufi-example",
  "name": "Example Module",
  "version": "1.0.0",
  "description": "Descrição curta do módulo.",
  "category": "network | security | system | ui | updates | sensors",
  "trust_level": "official",
  "author": "Autor",
  "required": false,
  "compatibility": {
    "platforms": ["espressif32"],
    "frameworks": ["arduino"],
    "boards": ["esp32*"],
    "min_flash_mb": 4,
    "notes": "Requisitos adicionais de hardware ou SDK."
  },
  "dependencies": {
    "modules": ["eufi-core"],
    "pio_lib_deps": [],
    "build_flags": []
  },
  "files": [
    {"source": "src/MyModule.h", "target": "lib/eufi/MyModule.h", "kind": "code"}
  ],
  "web": {
    "has_ui": true,
    "section_id": "example",
    "section_title": "Example",
    "api_endpoints": ["GET /api/example"]
  },
  "options": [
    {
      "key": "sample_interval_ms",
      "label": "Sample Interval (ms)",
      "type": "int",
      "default": 1000,
      "min": 100,
      "max": 60000
    }
  ],
  "cpp": {
    "header": "MyModule.h",
    "class": "MyModule",
    "instance": "example",
    "define": "EUFI_MODULE_EXAMPLE"
  },
  "checksums": {
    "src/MyModule.h": "<sha256-hex>"
  }
}
```

## Confiança e Verificação

- Pacotes com `trust_level != "official"` são marcados como **não verificados** (`verified = false`), gerando avisos explícitos e bloqueando a instalação até aprovação consciente do usuário.
- Se `checksums` for informado, o instalador valida o SHA-256 de cada arquivo antes de planejar a cópia.
