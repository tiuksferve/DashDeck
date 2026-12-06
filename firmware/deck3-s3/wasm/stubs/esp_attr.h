// WebAssembly: as tabelas grandes ficam na memória linear (não há PSRAM).
#pragma once
#define EXT_RAM_BSS_ATTR
#define IRAM_ATTR
#define DRAM_ATTR
