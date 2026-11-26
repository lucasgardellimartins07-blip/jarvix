// jarvix_whisper: API C mínima e estável sobre o whisper.cpp, para o Python (ctypes).
//
// Por que existe: a struct whisper_full_params tem dezenas de campos e muda de
// layout entre versões do whisper.cpp; mapeá-la direto no ctypes quebraria em
// silêncio a cada atualização. Aqui o Python só vê tipos simples e uma struct
// própria (jw_params) versionada por nós.
//
// Também expõe a enumeração de dispositivos do ggml (nome, tipo, VRAM livre e
// total), usada pela detecção automática de hardware do Jarvix.
//
// Nenhuma função acessa a rede: o modelo é sempre um arquivo local.

#include "whisper.h"
#include "ggml-backend.h"

#include <cmath>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#if defined(_WIN32)
#define JW_API extern "C" __declspec(dllexport)
#else
#define JW_API extern "C" __attribute__((visibility("default")))
#endif

#define JW_PARAMS_VERSION 1

// Mantenha igual ao ctypes em jarvix/stt_whispercpp.py (_JwParams).
struct jw_params {
    int32_t version;  // JW_PARAMS_VERSION
    int32_t n_threads;
    int32_t beam_size;  // 1 = guloso
    int32_t audio_ctx;  // 0 = padrão (janela de 30 s)
    const char * language;
    const char * initial_prompt;  // NULL ou "" = sem
    float temperature;
    float temperature_inc;  // 0 = sem fallback de temperatura
    float no_speech_thold;
    float logprob_thold;
    float entropy_thold;
    int32_t no_context;
    int32_t suppress_blank;
    int32_t suppress_nst;
};

namespace {

std::mutex g_log_mutex;
std::string g_log;
bool g_log_echo = false;

void log_callback(enum ggml_log_level level, const char * text, void *) {
    std::lock_guard<std::mutex> lock(g_log_mutex);
    if (g_log.size() > (1u << 20)) {
        g_log.erase(0, g_log.size() / 2);  // nunca cresce sem limite
    }
    g_log += text;
    if (g_log_echo && level >= GGML_LOG_LEVEL_WARN) {
        fputs(text, stderr);
    }
}

struct jw_handle {
    whisper_context * ctx = nullptr;
    std::mutex mutex;  // whisper_full não é thread-safe no mesmo contexto
    int gpu = 0;
    std::vector<float> avg_logprob;
};

}  // namespace

JW_API int jw_api_version(void) { return JW_PARAMS_VERSION; }

JW_API const char * jw_whisper_version(void) { return whisper_version(); }

JW_API const char * jw_system_info(void) { return whisper_print_system_info(); }

JW_API void jw_log_setup(int echo_warnings) {
    g_log_echo = echo_warnings != 0;
    whisper_log_set(log_callback, nullptr);
    ggml_log_set(log_callback, nullptr);
}

// Copia o log acumulado para buf (truncado) e o limpa. Retorna o tamanho total.
JW_API int jw_log_take(char * buf, int buf_len) {
    std::lock_guard<std::mutex> lock(g_log_mutex);
    const int total = (int) g_log.size();
    if (buf && buf_len > 0) {
        const int n = total < buf_len - 1 ? total : buf_len - 1;
        memcpy(buf, g_log.data(), n);
        buf[n] = '\0';
    }
    g_log.clear();
    return total;
}

// Carrega os backends dinâmicos (ggml-cpu-*.dll, ggml-vulkan.dll...) da pasta.
// Um backend que não abre (ex.: sem driver Vulkan) é só ignorado pelo ggml.
JW_API void jw_load_backends(const char * dir) {
    if (dir && *dir) {
        ggml_backend_load_all_from_path(dir);
    } else {
        ggml_backend_load_all();
    }
}

JW_API int jw_device_count(void) { return (int) ggml_backend_dev_count(); }

// type: 0 = CPU, 1 = GPU, 2 = GPU integrada, 3 = acelerador (enum ggml_backend_dev_type).
JW_API int jw_device_info(int index, char * name, int name_len, char * desc, int desc_len, int * type,
                          uint64_t * mem_free, uint64_t * mem_total) {
    if (index < 0 || index >= (int) ggml_backend_dev_count()) {
        return -1;
    }
    ggml_backend_dev_t dev = ggml_backend_dev_get(index);
    const char * n = ggml_backend_dev_name(dev);
    const char * d = ggml_backend_dev_description(dev);
    if (name && name_len > 0) {
        snprintf(name, name_len, "%s", n ? n : "");
    }
    if (desc && desc_len > 0) {
        snprintf(desc, desc_len, "%s", d ? d : "");
    }
    if (type) {
        *type = (int) ggml_backend_dev_type(dev);
    }
    size_t f = 0, t = 0;
    ggml_backend_dev_memory(dev, &f, &t);
    if (mem_free) *mem_free = f;
    if (mem_total) *mem_total = t;
    return 0;
}

// gpu_device: índice entre as GPUs (0 = a primeira). use_gpu = 0 força a CPU.
JW_API void * jw_init(const char * model_path, int use_gpu, int gpu_device, int flash_attn) {
    whisper_context_params cparams = whisper_context_default_params();
    cparams.use_gpu = use_gpu != 0;
    cparams.gpu_device = gpu_device;
    cparams.flash_attn = flash_attn != 0;
    {
        std::lock_guard<std::mutex> lock(g_log_mutex);
        g_log += "[jarvix] whisper_init\n";
    }
    whisper_context * ctx = whisper_init_from_file_with_params(model_path, cparams);
    if (!ctx) {
        return nullptr;
    }
    auto * h = new jw_handle();
    h->ctx = ctx;
    // O whisper.cpp só anuncia no log qual backend ficou com o modelo.
    {
        std::lock_guard<std::mutex> lock(g_log_mutex);
        const size_t start = g_log.rfind("[jarvix] whisper_init");
        const std::string recent = start == std::string::npos ? g_log : g_log.substr(start);
        // "using X backend" sai ANTES de iniciar a GPU, que ainda pode falhar
        // ("failed to initialize"); aí o whisper.cpp segue só na CPU.
        h->gpu = use_gpu && recent.find("using ") != std::string::npos &&
                 recent.find("no GPU found") == std::string::npos &&
                 recent.find("failed to initialize") == std::string::npos ? 1 : 0;
    }
    return h;
}

JW_API int jw_uses_gpu(void * handle) { return handle ? ((jw_handle *) handle)->gpu : 0; }

JW_API void jw_free(void * handle) {
    if (!handle) return;
    auto * h = (jw_handle *) handle;
    whisper_free(h->ctx);
    delete h;
}

// Retorna 0 em sucesso. O resultado fica no contexto até a próxima chamada.
JW_API int jw_full(void * handle, const float * samples, int n_samples, const jw_params * p) {
    if (!handle || !p || p->version != JW_PARAMS_VERSION) {
        return -100;
    }
    auto * h = (jw_handle *) handle;
    std::lock_guard<std::mutex> lock(h->mutex);

    const bool beam = p->beam_size > 1;
    whisper_full_params w = whisper_full_default_params(beam ? WHISPER_SAMPLING_BEAM_SEARCH : WHISPER_SAMPLING_GREEDY);
    w.n_threads = p->n_threads > 0 ? p->n_threads : w.n_threads;
    if (beam) {
        w.beam_search.beam_size = p->beam_size;
    }
    w.audio_ctx = p->audio_ctx;
    w.language = p->language && *p->language ? p->language : "pt";
    w.detect_language = false;
    w.translate = false;
    w.initial_prompt = p->initial_prompt && *p->initial_prompt ? p->initial_prompt : nullptr;
    w.temperature = p->temperature;
    w.temperature_inc = p->temperature_inc;
    w.no_speech_thold = p->no_speech_thold;
    w.logprob_thold = p->logprob_thold;
    w.entropy_thold = p->entropy_thold;
    w.no_context = p->no_context != 0;
    w.suppress_blank = p->suppress_blank != 0;
    w.suppress_nst = p->suppress_nst != 0;
    w.print_progress = false;
    w.print_realtime = false;
    w.print_timestamps = false;
    w.print_special = false;

    const int rc = whisper_full(h->ctx, w, samples, n_samples);
    h->avg_logprob.clear();
    if (rc != 0) {
        return rc;
    }
    // Confiança média por segmento, como o avg_logprob do faster-whisper:
    // média do log da probabilidade dos tokens de texto (sem os especiais).
    const whisper_token eot = whisper_token_eot(h->ctx);
    const int n_seg = whisper_full_n_segments(h->ctx);
    for (int s = 0; s < n_seg; ++s) {
        double sum = 0.0;
        int count = 0;
        const int n_tok = whisper_full_n_tokens(h->ctx, s);
        for (int t = 0; t < n_tok; ++t) {
            const whisper_token_data td = whisper_full_get_token_data(h->ctx, s, t);
            if (td.id >= eot) continue;
            sum += td.plog;
            ++count;
        }
        h->avg_logprob.push_back(count ? (float) (sum / count) : -10.0f);
    }
    return 0;
}

JW_API int jw_n_segments(void * handle) {
    return handle ? whisper_full_n_segments(((jw_handle *) handle)->ctx) : 0;
}

JW_API const char * jw_segment_text(void * handle, int i) {
    return whisper_full_get_segment_text(((jw_handle *) handle)->ctx, i);
}

JW_API float jw_segment_no_speech(void * handle, int i) {
    return whisper_full_get_segment_no_speech_prob(((jw_handle *) handle)->ctx, i);
}

JW_API float jw_segment_avg_logprob(void * handle, int i) {
    auto * h = (jw_handle *) handle;
    return i >= 0 && i < (int) h->avg_logprob.size() ? h->avg_logprob[i] : -10.0f;
}

JW_API int64_t jw_segment_t0(void * handle, int i) {
    return whisper_full_get_segment_t0(((jw_handle *) handle)->ctx, i);
}

JW_API int64_t jw_segment_t1(void * handle, int i) {
    return whisper_full_get_segment_t1(((jw_handle *) handle)->ctx, i);
}
