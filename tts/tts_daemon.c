#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "onnxruntime_c_api.h"

#define H_DIM 768
#define N_LAYERS 12
#define N_VQ 16
#define V_AUDIO 1024
#define AUDIO_PAD 1024
#define TOK_TPS 3
#define TOK_TPE 4
#define TOK_SGS 5
#define TOK_EOS 6
#define STYLE_ID 16
#define REP_WIN 64
#define TOP_K 25

static const OrtApi *g_ort = NULL;

static void check_ort(OrtStatus *st) {
    if (st != NULL) {
        const char *msg = g_ort->GetErrorMessage(st);
        fprintf(stderr, "ORT error: %s\n", msg);
        g_ort->ReleaseStatus(st);
        exit(1);
    }
}

static float f16_to_f32(uint16_t h) {
    uint32_t sign = (uint32_t)(h & 0x8000u) << 16;
    uint32_t exp = (h >> 10) & 0x1fu;
    uint32_t mant = h & 0x03ffu;
    uint32_t bits;
    if (exp == 0) {
        if (mant == 0) {
            bits = sign;
        } else {
            exp = 1;
            while ((mant & 0x0400u) == 0) {
                mant <<= 1;
                exp--;
            }
            mant &= 0x03ffu;
            bits = sign | ((exp + 112u) << 23) | (mant << 13);
        }
    } else if (exp == 31) {
        bits = sign | 0x7f800000u | (mant << 13);
    } else {
        bits = sign | ((exp + 112u) << 23) | (mant << 13);
    }
    float out;
    memcpy(&out, &bits, sizeof(out));
    return out;
}

static uint64_t rng_state = 88172645463325252ULL;

static float rand01(void) {
    uint64_t x = rng_state;
    x ^= x >> 12;
    x ^= x << 25;
    x ^= x >> 27;
    rng_state = x;
    return (float)((x * 2685821657736338717ULL) >> 40) * (1.0f / 16777216.0f);
}

typedef struct {
    int ring[N_VQ][REP_WIN];
    int cnt[N_VQ][V_AUDIO];
    int len[N_VQ];
    int pos[N_VQ];
} RepHist;

static void rep_reset(RepHist *r) {
    memset(r, 0, sizeof(*r));
}

static void rep_add(RepHist *r, int ch, int code) {
    if (code < 0 || code >= V_AUDIO) return;
    if (r->len[ch] < REP_WIN) {
        r->ring[ch][r->len[ch]++] = code;
        r->cnt[ch][code]++;
    } else {
        int old = r->ring[ch][r->pos[ch]];
        if (r->cnt[ch][old] > 0) r->cnt[ch][old]--;
        r->ring[ch][r->pos[ch]] = code;
        r->cnt[ch][code]++;
        r->pos[ch] = (r->pos[ch] + 1) % REP_WIN;
    }
}

static float dot768(const float *a, const float *b) {
    float s0 = 0.0f, s1 = 0.0f, s2 = 0.0f, s3 = 0.0f;
    for (int i = 0; i < H_DIM; i += 4) {
        s0 += a[i] * b[i];
        s1 += a[i + 1] * b[i + 1];
        s2 += a[i + 2] * b[i + 2];
        s3 += a[i + 3] * b[i + 3];
    }
    return (s0 + s1) + (s2 + s3);
}

static int sample_code(const float *vec, const float *emb_ch, RepHist *rep, int ch) {
    int cand_idx[TOP_K];
    float cand_val[TOP_K];
    for (int i = 0; i < TOP_K; i++) {
        cand_idx[i] = 0;
        cand_val[i] = -1e30f;
    }
    for (int v = 0; v < V_AUDIO; v++) {
        float lg = dot768(vec, emb_ch + (size_t)v * H_DIM);
        if (rep->cnt[ch][v] > 0) {
            lg = lg < 0.0f ? lg * 1.2f : lg / 1.2f;
        }
        lg *= 1.25f;
        if (lg > cand_val[TOP_K - 1]) {
            int p = TOP_K - 1;
            while (p > 0 && lg > cand_val[p - 1]) {
                cand_val[p] = cand_val[p - 1];
                cand_idx[p] = cand_idx[p - 1];
                p--;
            }
            cand_val[p] = lg;
            cand_idx[p] = v;
        }
    }
    float probs[TOP_K];
    float mx = cand_val[0];
    float sum = 0.0f;
    for (int i = 0; i < TOP_K; i++) {
        probs[i] = expf(cand_val[i] - mx);
        sum += probs[i];
    }
    float inv = 1.0f / sum;
    for (int i = 0; i < TOP_K; i++) probs[i] *= inv;
    float cum = 0.0f;
    float ksum = 0.0f;
    for (int i = 0; i < TOP_K; i++) {
        float p = probs[i];
        if (cum < 0.95f) {
            ksum += p;
        } else {
            probs[i] = 0.0f;
        }
        cum += p;
    }
    float r = rand01() * ksum;
    float acc = 0.0f;
    int chosen = cand_idx[0];
    for (int i = 0; i < TOP_K; i++) {
        if (probs[i] <= 0.0f) break;
        acc += probs[i];
        if (r <= acc) {
            chosen = cand_idx[i];
            break;
        }
    }
    rep_add(rep, ch, chosen);
    return chosen;
}

static const int64_t CODEC_CTX[12] = {500, 500, 500, 500, 800, 800, 1200, 1200, 1600, 1600, 1600, 1600};

typedef struct {
    uint32_t vt;
    float anchor[H_DIM];
    float *text_emb;
    float *audio_emb;
    OrtEnv *env;
    OrtMemoryInfo *mem;
    OrtSession *sess_pre;
    OrtSession *sess_dec;
    OrtSession *sess_ac;
    OrtSession *sess_codec;
} Engine;

static OrtSession *load_session(OrtEnv *env, OrtSessionOptions *so, const char *dir, const char *name) {
    char path[4096];
    snprintf(path, sizeof(path), "%s/%s", dir, name);
    OrtSession *s = NULL;
    check_ort(g_ort->CreateSession(env, path, so, &s));
    return s;
}

static void load_heads(Engine *e, const char *dir) {
    char path[4096];
    snprintf(path, sizeof(path), "%s/heads.bin", dir);
    FILE *f = fopen(path, "rb");
    if (!f) {   /* older exports used this name */
        snprintf(path, sizeof(path), "%s/heads_bantoi.bin", dir);
        f = fopen(path, "rb");
    }
    if (!f) {
        fprintf(stderr, "Cannot open %s\n", path);
        exit(1);
    }
    uint32_t hdr[4];
    if (fread(hdr, sizeof(uint32_t), 4, f) != 4 || hdr[0] != 0x564E5433u) {
        fprintf(stderr, "Bad heads file\n");
        exit(1);
    }
    e->vt = hdr[1];
    uint32_t nvq = hdr[2];
    uint32_t va = hdr[3];
    if (nvq != N_VQ || va != V_AUDIO) {
        fprintf(stderr, "Unexpected heads dims\n");
        exit(1);
    }
    if (fread(e->anchor, sizeof(float), H_DIM, f) != H_DIM) exit(1);
    size_t nt = (size_t)e->vt * H_DIM;
    size_t na = (size_t)N_VQ * V_AUDIO * H_DIM;
    uint16_t *tmp = (uint16_t *)malloc((nt > na ? nt : na) * sizeof(uint16_t));
    e->text_emb = (float *)malloc(nt * sizeof(float));
    e->audio_emb = (float *)malloc(na * sizeof(float));
    if (fread(tmp, sizeof(uint16_t), nt, f) != nt) exit(1);
    for (size_t i = 0; i < nt; i++) e->text_emb[i] = f16_to_f32(tmp[i]);
    if (fread(tmp, sizeof(uint16_t), na, f) != na) exit(1);
    for (size_t i = 0; i < na; i++) e->audio_emb[i] = f16_to_f32(tmp[i]);
    free(tmp);
    fclose(f);
}

static const char *PRE_IN[1] = {"inputs_embeds"};
static const char *DEC_IN[26] = {
    "inputs_embeds", "position_ids",
    "past_k_0", "past_k_1", "past_k_2", "past_k_3", "past_k_4", "past_k_5",
    "past_k_6", "past_k_7", "past_k_8", "past_k_9", "past_k_10", "past_k_11",
    "past_v_0", "past_v_1", "past_v_2", "past_v_3", "past_v_4", "past_v_5",
    "past_v_6", "past_v_7", "past_v_8", "past_v_9", "past_v_10", "past_v_11"
};
static const char *BB_OUT[25] = {
    "hidden",
    "present_k_0", "present_k_1", "present_k_2", "present_k_3", "present_k_4", "present_k_5",
    "present_k_6", "present_k_7", "present_k_8", "present_k_9", "present_k_10", "present_k_11",
    "present_v_0", "present_v_1", "present_v_2", "present_v_3", "present_v_4", "present_v_5",
    "present_v_6", "present_v_7", "present_v_8", "present_v_9", "present_v_10", "present_v_11"
};
static const char *AC_IN[4] = {"token_emb", "position_ids", "past_k_0", "past_v_0"};
static const char *AC_OUT[3] = {"hidden", "present_k_0", "present_v_0"};

static const char *CODEC_IN[54] = {
    "audio_codes", "audio_code_lengths",
    "transformer_offset_0", "transformer_offset_1", "transformer_offset_2", "transformer_offset_3",
    "attn_offset_0", "attn_cached_keys_0", "attn_cached_values_0", "attn_cached_positions_0",
    "attn_offset_1", "attn_cached_keys_1", "attn_cached_values_1", "attn_cached_positions_1",
    "attn_offset_2", "attn_cached_keys_2", "attn_cached_values_2", "attn_cached_positions_2",
    "attn_offset_3", "attn_cached_keys_3", "attn_cached_values_3", "attn_cached_positions_3",
    "attn_offset_4", "attn_cached_keys_4", "attn_cached_values_4", "attn_cached_positions_4",
    "attn_offset_5", "attn_cached_keys_5", "attn_cached_values_5", "attn_cached_positions_5",
    "attn_offset_6", "attn_cached_keys_6", "attn_cached_values_6", "attn_cached_positions_6",
    "attn_offset_7", "attn_cached_keys_7", "attn_cached_values_7", "attn_cached_positions_7",
    "attn_offset_8", "attn_cached_keys_8", "attn_cached_values_8", "attn_cached_positions_8",
    "attn_offset_9", "attn_cached_keys_9", "attn_cached_values_9", "attn_cached_positions_9",
    "attn_offset_10", "attn_cached_keys_10", "attn_cached_values_10", "attn_cached_positions_10",
    "attn_offset_11", "attn_cached_keys_11", "attn_cached_values_11", "attn_cached_positions_11"
};
static const char *CODEC_OUT[54] = {
    "audio", "audio_lengths",
    "transformer_offset_out_0", "transformer_offset_out_1", "transformer_offset_out_2", "transformer_offset_out_3",
    "attn_offset_out_0", "attn_cached_keys_out_0", "attn_cached_values_out_0", "attn_cached_positions_out_0",
    "attn_offset_out_1", "attn_cached_keys_out_1", "attn_cached_values_out_1", "attn_cached_positions_out_1",
    "attn_offset_out_2", "attn_cached_keys_out_2", "attn_cached_values_out_2", "attn_cached_positions_out_2",
    "attn_offset_out_3", "attn_cached_keys_out_3", "attn_cached_values_out_3", "attn_cached_positions_out_3",
    "attn_offset_out_4", "attn_cached_keys_out_4", "attn_cached_values_out_4", "attn_cached_positions_out_4",
    "attn_offset_out_5", "attn_cached_keys_out_5", "attn_cached_values_out_5", "attn_cached_positions_out_5",
    "attn_offset_out_6", "attn_cached_keys_out_6", "attn_cached_values_out_6", "attn_cached_positions_out_6",
    "attn_offset_out_7", "attn_cached_keys_out_7", "attn_cached_values_out_7", "attn_cached_positions_out_7",
    "attn_offset_out_8", "attn_cached_keys_out_8", "attn_cached_values_out_8", "attn_cached_positions_out_8",
    "attn_offset_out_9", "attn_cached_keys_out_9", "attn_cached_values_out_9", "attn_cached_positions_out_9",
    "attn_offset_out_10", "attn_cached_keys_out_10", "attn_cached_values_out_10", "attn_cached_positions_out_10",
    "attn_offset_out_11", "attn_cached_keys_out_11", "attn_cached_values_out_11", "attn_cached_positions_out_11"
};

static int acoustic_frame(Engine *e, const float *h, RepHist *rep, int32_t codes[N_VQ]) {
    float tok2[2 * H_DIM];
    memcpy(tok2, h, H_DIM * sizeof(float));
    memcpy(tok2 + H_DIM, e->text_emb + (size_t)TOK_SGS * H_DIM, H_DIM * sizeof(float));
    int64_t pos2[2] = {0, 1};
    int64_t sh_tok2[3] = {1, 2, H_DIM};
    int64_t sh_pos2[2] = {1, 2};
    int64_t sh_empty[4] = {1, 8, 0, 96};
    float dummy = 0.0f;

    OrtValue *in_vals[4] = {NULL, NULL, NULL, NULL};
    check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, tok2, sizeof(tok2), sh_tok2, 3, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &in_vals[0]));
    check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, pos2, sizeof(pos2), sh_pos2, 2, ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64, &in_vals[1]));
    check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, &dummy, 0, sh_empty, 4, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &in_vals[2]));
    check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, &dummy, 0, sh_empty, 4, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &in_vals[3]));

    OrtValue *out_vals[3] = {NULL, NULL, NULL};
    check_ort(g_ort->Run(e->sess_ac, NULL, AC_IN, (const OrtValue *const *)in_vals, 4, AC_OUT, 3, out_vals));
    for (int i = 0; i < 4; i++) g_ort->ReleaseValue(in_vals[i]);

    float *hid = NULL;
    check_ort(g_ort->GetTensorMutableData(out_vals[0], (void **)&hid));
    float slot0[H_DIM];
    float vec[H_DIM];
    memcpy(slot0, hid, H_DIM * sizeof(float));
    memcpy(vec, hid + H_DIM, H_DIM * sizeof(float));
    g_ort->ReleaseValue(out_vals[0]);

    OrtValue *pk = out_vals[1];
    OrtValue *pv = out_vals[2];
    codes[0] = sample_code(vec, e->audio_emb, rep, 0);

    int64_t sh_tok1[3] = {1, 1, H_DIM};
    int64_t sh_pos1[2] = {1, 1};
    for (int ch = 1; ch < N_VQ; ch++) {
        float *emb_prev = e->audio_emb + ((size_t)(ch - 1) * V_AUDIO + (size_t)codes[ch - 1]) * H_DIM;
        int64_t pos1[1] = {ch + 1};
        OrtValue *step_in[4] = {NULL, NULL, pk, pv};
        check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, emb_prev, H_DIM * sizeof(float), sh_tok1, 3, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &step_in[0]));
        check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, pos1, sizeof(pos1), sh_pos1, 2, ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64, &step_in[1]));
        OrtValue *step_out[3] = {NULL, NULL, NULL};
        check_ort(g_ort->Run(e->sess_ac, NULL, AC_IN, (const OrtValue *const *)step_in, 4, AC_OUT, 3, step_out));
        g_ort->ReleaseValue(step_in[0]);
        g_ort->ReleaseValue(step_in[1]);
        g_ort->ReleaseValue(pk);
        g_ort->ReleaseValue(pv);
        float *shid = NULL;
        check_ort(g_ort->GetTensorMutableData(step_out[0], (void **)&shid));
        memcpy(vec, shid, H_DIM * sizeof(float));
        g_ort->ReleaseValue(step_out[0]);
        pk = step_out[1];
        pv = step_out[2];
        codes[ch] = sample_code(vec, e->audio_emb + (size_t)ch * V_AUDIO * H_DIM, rep, ch);
    }
    g_ort->ReleaseValue(pk);
    g_ort->ReleaseValue(pv);

    int best_tok = 0;
    float best_val = -1e30f;
    for (uint32_t v = 0; v < e->vt; v++) {
        float lg = dot768(slot0, e->text_emb + (size_t)v * H_DIM);
        if (lg > best_val) {
            best_val = lg;
            best_tok = (int)v;
        }
    }
    return best_tok == TOK_EOS;
}

typedef struct {
    OrtValue *vals[52];
    void *owned[52];
} CodecState;

static void codec_state_init(Engine *e, CodecState *cs) {
    memset(cs, 0, sizeof(*cs));
    int64_t sh1[1] = {1};
    for (int i = 0; i < 4; i++) {
        int32_t *p = (int32_t *)calloc(1, sizeof(int32_t));
        cs->owned[i] = p;
        check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, p, sizeof(int32_t), sh1, 1, ONNX_TENSOR_ELEMENT_DATA_TYPE_INT32, &cs->vals[i]));
    }
    for (int a = 0; a < 12; a++) {
        int base = 4 + a * 4;
        int64_t ctx = CODEC_CTX[a];
        int32_t *off = (int32_t *)calloc(1, sizeof(int32_t));
        cs->owned[base] = off;
        check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, off, sizeof(int32_t), sh1, 1, ONNX_TENSOR_ELEMENT_DATA_TYPE_INT32, &cs->vals[base]));

        size_t nkv = (size_t)4 * (size_t)ctx * 64;
        int64_t sh_kv[4] = {1, 4, ctx, 64};
        float *ck = (float *)calloc(nkv, sizeof(float));
        float *cv = (float *)calloc(nkv, sizeof(float));
        cs->owned[base + 1] = ck;
        cs->owned[base + 2] = cv;
        check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, ck, nkv * sizeof(float), sh_kv, 4, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &cs->vals[base + 1]));
        check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, cv, nkv * sizeof(float), sh_kv, 4, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &cs->vals[base + 2]));

        int64_t sh_pos[2] = {1, ctx};
        int32_t *cp = (int32_t *)malloc((size_t)ctx * sizeof(int32_t));
        for (int64_t k = 0; k < ctx; k++) cp[k] = -1;
        cs->owned[base + 3] = cp;
        check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, cp, (size_t)ctx * sizeof(int32_t), sh_pos, 2, ONNX_TENSOR_ELEMENT_DATA_TYPE_INT32, &cs->vals[base + 3]));
    }
}

static void codec_state_free(CodecState *cs) {
    for (int i = 0; i < 52; i++) {
        if (cs->vals[i]) g_ort->ReleaseValue(cs->vals[i]);
        if (cs->owned[i]) free(cs->owned[i]);
        cs->vals[i] = NULL;
        cs->owned[i] = NULL;
    }
}

static void emit_codec_chunk(Engine *e, CodecState *cs, const int32_t *codes_buf, int n_frames, float *hp_x1, float *hp_y1, int emit_stdout) {
    int64_t sh_codes[3] = {1, n_frames, N_VQ};
    int64_t sh_len[1] = {1};
    int32_t len_val[1] = {n_frames};

    OrtValue *in_vals[54];
    check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, (void *)codes_buf, (size_t)n_frames * N_VQ * sizeof(int32_t), sh_codes, 3, ONNX_TENSOR_ELEMENT_DATA_TYPE_INT32, &in_vals[0]));
    check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, len_val, sizeof(len_val), sh_len, 1, ONNX_TENSOR_ELEMENT_DATA_TYPE_INT32, &in_vals[1]));
    for (int i = 0; i < 52; i++) in_vals[2 + i] = cs->vals[i];

    OrtValue *out_vals[54];
    memset(out_vals, 0, sizeof(out_vals));
    check_ort(g_ort->Run(e->sess_codec, NULL, CODEC_IN, (const OrtValue *const *)in_vals, 54, CODEC_OUT, 54, out_vals));

    g_ort->ReleaseValue(in_vals[0]);
    g_ort->ReleaseValue(in_vals[1]);
    codec_state_free(cs);
    for (int i = 0; i < 52; i++) cs->vals[i] = out_vals[2 + i];

    if (emit_stdout) {
        float *aud = NULL;
        int32_t *alen_p = NULL;
        OrtTensorTypeAndShapeInfo *ainfo = NULL;
        int64_t adims[3] = {1, 2, 0};
        check_ort(g_ort->GetTensorMutableData(out_vals[0], (void **)&aud));
        check_ort(g_ort->GetTensorMutableData(out_vals[1], (void **)&alen_p));
        check_ort(g_ort->GetTensorTypeAndShape(out_vals[0], &ainfo));
        check_ort(g_ort->GetDimensions(ainfo, adims, 3));
        g_ort->ReleaseTensorTypeAndShapeInfo(ainfo);

        int32_t alen = alen_p[0];
        int64_t stride = adims[2];
        if (alen > stride) alen = (int32_t)stride;
        if (alen > 0) {
            int16_t *pcm = (int16_t *)malloc((size_t)alen * sizeof(int16_t));
            const float *c0 = aud;
            const float *c1 = aud + (adims[1] > 1 ? stride : 0);
            float x1 = *hp_x1, y1 = *hp_y1;
            for (int32_t i = 0; i < alen; i++) {
                float x = 0.5f * (c0[i] + c1[i]);
                float y = 0.9890f * (y1 + x - x1);
                x1 = x;
                y1 = y;
                y *= 1.32f;
                float ay = fabsf(y);
                if (ay > 0.65f) {
                    float over = 0.65f + 0.35f * tanhf((ay - 0.65f) / 0.35f);
                    y = y < 0.0f ? -over : over;
                }
                int v = (int)lrintf(y * 32767.0f);
                if (v > 32767) v = 32767;
                if (v < -32768) v = -32768;
                pcm[i] = (int16_t)v;
            }
            *hp_x1 = x1;
            *hp_y1 = y1;
            uint32_t nbytes = (uint32_t)alen * 2u;
            fwrite(&nbytes, sizeof(uint32_t), 1, stdout);
            fwrite(pcm, 1, nbytes, stdout);
            fflush(stdout);
            free(pcm);
        }
    }
    g_ort->ReleaseValue(out_vals[0]);
    g_ort->ReleaseValue(out_vals[1]);
}

static void synthesize(Engine *e, const int *phone_ids, int n_phones, int max_frames, int emit_stdout) {
    int T = n_phones + 3;
    float *prompt = (float *)malloc((size_t)T * H_DIM * sizeof(float));
    for (int t = 0; t < T; t++) {
        int tid = (t == 0) ? STYLE_ID : (t == 1) ? TOK_TPS : (t == T - 1) ? TOK_TPE : phone_ids[t - 2];
        if (tid < 0 || (uint32_t)tid >= e->vt) tid = 43;
        const float *te = e->text_emb + (size_t)tid * H_DIM;
        float *dst = prompt + (size_t)t * H_DIM;
        for (int j = 0; j < H_DIM; j++) dst[j] = te[j] + e->anchor[j];
    }

    int64_t sh_pre[3] = {1, T, H_DIM};
    OrtValue *pre_in[1] = {NULL};
    check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, prompt, (size_t)T * H_DIM * sizeof(float), sh_pre, 3, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &pre_in[0]));
    OrtValue *pre_out[25];
    memset(pre_out, 0, sizeof(pre_out));
    check_ort(g_ort->Run(e->sess_pre, NULL, PRE_IN, (const OrtValue *const *)pre_in, 1, BB_OUT, 25, pre_out));
    g_ort->ReleaseValue(pre_in[0]);
    free(prompt);

    float *pre_hid = NULL;
    check_ort(g_ort->GetTensorMutableData(pre_out[0], (void **)&pre_hid));
    float h[H_DIM];
    memcpy(h, pre_hid + (size_t)(T - 1) * H_DIM, H_DIM * sizeof(float));
    g_ort->ReleaseValue(pre_out[0]);

    OrtValue *past_kv[24];
    for (int i = 0; i < 24; i++) past_kv[i] = pre_out[1 + i];

    RepHist rep;
    rep_reset(&rep);
    CodecState cs;
    codec_state_init(e, &cs);

    int32_t frame_buf[32 * N_VQ];
    int buf_cnt = 0;
    int chunks_emitted = 0;
    float hp_x1 = 0.0f, hp_y1 = 0.0f;

    int64_t sh_dec_emb[3] = {1, 1, H_DIM};
    int64_t sh_dec_pos[2] = {1, 1};

    for (int step = 0; step < max_frames; step++) {
        int32_t codes[N_VQ];
        int eos = acoustic_frame(e, h, &rep, codes);
        memcpy(frame_buf + buf_cnt * N_VQ, codes, N_VQ * sizeof(int32_t));
        buf_cnt++;

        if (!eos && step + 1 < max_frames) {
            float se[H_DIM];
            const float *sgs_e = e->text_emb + (size_t)TOK_SGS * H_DIM;
            for (int j = 0; j < H_DIM; j++) se[j] = sgs_e[j] + e->anchor[j];
            for (int ch = 0; ch < N_VQ; ch++) {
                const float *ae = e->audio_emb + ((size_t)ch * V_AUDIO + (size_t)codes[ch]) * H_DIM;
                for (int j = 0; j < H_DIM; j++) se[j] += ae[j];
            }
            int64_t pos_val[1] = {T + step};
            OrtValue *dec_in[26];
            check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, se, sizeof(se), sh_dec_emb, 3, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &dec_in[0]));
            check_ort(g_ort->CreateTensorWithDataAsOrtValue(e->mem, pos_val, sizeof(pos_val), sh_dec_pos, 2, ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64, &dec_in[1]));
            for (int i = 0; i < 24; i++) dec_in[2 + i] = past_kv[i];

            OrtValue *dec_out[25];
            memset(dec_out, 0, sizeof(dec_out));
            check_ort(g_ort->Run(e->sess_dec, NULL, DEC_IN, (const OrtValue *const *)dec_in, 26, BB_OUT, 25, dec_out));
            g_ort->ReleaseValue(dec_in[0]);
            g_ort->ReleaseValue(dec_in[1]);
            for (int i = 0; i < 24; i++) {
                g_ort->ReleaseValue(past_kv[i]);
                past_kv[i] = dec_out[1 + i];
            }
            float *dhid = NULL;
            check_ort(g_ort->GetTensorMutableData(dec_out[0], (void **)&dhid));
            memcpy(h, dhid, H_DIM * sizeof(float));
            g_ort->ReleaseValue(dec_out[0]);
        }

        int target = (chunks_emitted == 0) ? 4 : (chunks_emitted == 1) ? 6 : 12;
        if (buf_cnt >= target || eos || step + 1 == max_frames) {
            emit_codec_chunk(e, &cs, frame_buf, buf_cnt, &hp_x1, &hp_y1, emit_stdout);
            buf_cnt = 0;
            chunks_emitted++;
        }
        if (eos) break;
    }

    for (int i = 0; i < 24; i++) g_ort->ReleaseValue(past_kv[i]);
    codec_state_free(&cs);
}

int main(int argc, char **argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: %s <model_dir> <threads>\n", argv[0]);
        return 1;
    }
    const char *dir = argv[1];
    int threads = atoi(argv[2]);
    if (threads < 1) threads = 2;

    rng_state ^= (uint64_t)time(NULL) * 6364136223846793005ULL;
    g_ort = OrtGetApiBase()->GetApi(17);
    if (!g_ort) {
        g_ort = OrtGetApiBase()->GetApi(14);
    }
    if (!g_ort) {
        fprintf(stderr, "Cannot init OrtApi\n");
        return 1;
    }

    Engine e;
    memset(&e, 0, sizeof(e));
    load_heads(&e, dir);

    check_ort(g_ort->CreateEnv(ORT_LOGGING_LEVEL_ERROR, "tts", &e.env));
    check_ort(g_ort->CreateCpuMemoryInfo(OrtArenaAllocator, OrtMemTypeDefault, &e.mem));

    OrtSessionOptions *so = NULL;
    check_ort(g_ort->CreateSessionOptions(&so));
    check_ort(g_ort->SetIntraOpNumThreads(so, threads));
    check_ort(g_ort->SetInterOpNumThreads(so, 1));
    check_ort(g_ort->SetSessionGraphOptimizationLevel(so, ORT_ENABLE_ALL));
    OrtStatus *cfg_st = g_ort->AddSessionConfigEntry(so, "session.intra_op.allow_spinning", "0");
    if (cfg_st) g_ort->ReleaseStatus(cfg_st);

    e.sess_pre = load_session(e.env, so, dir, "vieneu_prefill.onnx");
    e.sess_dec = load_session(e.env, so, dir, "vieneu_decode_step.onnx");
    e.sess_ac = load_session(e.env, so, dir, "vieneu_acoustic_cached.onnx");
    e.sess_codec = load_session(e.env, so, dir, "moss_audio_tokenizer_decode_step.onnx");
    g_ort->ReleaseSessionOptions(so);

    int warm_ids[3] = {50, 60, 45};
    synthesize(&e, warm_ids, 3, 4, 0);

    printf("READY\n");
    fflush(stdout);

    static char line[65536];
    static int ids[4096];
    while (fgets(line, sizeof(line), stdin)) {
        char *p = line;
        char *endp = NULL;
        long max_f = strtol(p, &endp, 10);
        if (endp == p || max_f <= 0) {
            uint32_t zero = 0;
            fwrite(&zero, sizeof(uint32_t), 1, stdout);
            fflush(stdout);
            continue;
        }
        if (max_f > 300) max_f = 300;
        p = endp;
        int n = 0;
        while (n < 4096) {
            long v = strtol(p, &endp, 10);
            if (endp == p) break;
            ids[n++] = (int)v;
            p = endp;
        }
        if (n > 0) {
            synthesize(&e, ids, n, (int)max_f, 1);
        }
        uint32_t zero = 0;
        fwrite(&zero, sizeof(uint32_t), 1, stdout);
        fflush(stdout);
    }
    return 0;
}
