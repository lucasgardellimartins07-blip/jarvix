# Biblioteca nativa do reconhecimento de voz do Jarvix (whisper.cpp + jarvix_whisper).
# Não chame direto: use native\build_whisper.ps1 (ambiente de desenvolvimento).
cmake_minimum_required(VERSION 3.21)
project(jarvix_whisper CXX C)

set(WHISPER_CPP_DIR "" CACHE PATH "Código-fonte do whisper.cpp (tag fixada pelo build_whisper.ps1)")
if (NOT EXISTS "${WHISPER_CPP_DIR}/CMakeLists.txt")
    message(FATAL_ERROR "WHISPER_CPP_DIR inválido: ${WHISPER_CPP_DIR}")
endif()

# Só a biblioteca: nada de exemplos, testes ou servidor no pacote do Jarvix.
set(WHISPER_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(WHISPER_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(WHISPER_BUILD_SERVER OFF CACHE BOOL "" FORCE)
add_subdirectory("${WHISPER_CPP_DIR}" whisper.cpp)

add_library(jarvix_whisper SHARED jarvix_whisper.cpp)
target_link_libraries(jarvix_whisper PRIVATE whisper ggml)
target_compile_features(jarvix_whisper PRIVATE cxx_std_17)
