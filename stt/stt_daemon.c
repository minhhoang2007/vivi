// Keeps the Zipformer model in RAM: reads one wav path per line from stdin and
// prints one transcript per line to stdout. The model is loaded once instead of per request.
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "sherpa-onnx/c-api/c-api.h"

int main(int argc, char **argv) {
  if (argc < 6) {
    fprintf(stderr, "usage: %s encoder decoder joiner tokens threads [method]\n", argv[0]);
    return 1;
  }
  SherpaOnnxOfflineRecognizerConfig c;
  memset(&c, 0, sizeof(c));
  c.feat_config.sample_rate = 16000;
  c.feat_config.feature_dim = 80;
  c.model_config.transducer.encoder = argv[1];
  c.model_config.transducer.decoder = argv[2];
  c.model_config.transducer.joiner = argv[3];
  c.model_config.tokens = argv[4];
  c.model_config.num_threads = atoi(argv[5]);
  c.model_config.provider = "cpu";
  c.decoding_method = argc > 6 ? argv[6] : "modified_beam_search";
  c.max_active_paths = 4;
  const SherpaOnnxOfflineRecognizer *rec = SherpaOnnxCreateOfflineRecognizer(&c);
  if (!rec) { fprintf(stderr, "cannot load model\n"); return 1; }
  printf("READY\n");
  fflush(stdout);
  char path[4096];
  while (fgets(path, sizeof(path), stdin)) {
    path[strcspn(path, "\r\n")] = 0;
    if (!path[0]) continue;
    const SherpaOnnxWave *w = SherpaOnnxReadWave(path);
    if (!w) { printf("\n"); fflush(stdout); continue; }
    const SherpaOnnxOfflineStream *s = SherpaOnnxCreateOfflineStream(rec);
    SherpaOnnxAcceptWaveformOffline(s, w->sample_rate, w->samples, w->num_samples);
    SherpaOnnxDecodeOfflineStream(rec, s);
    const SherpaOnnxOfflineRecognizerResult *r = SherpaOnnxGetOfflineStreamResult(s);
    /* text \t mean confidence \t minimum confidence (per-token log-probs) */
    float sum = 0, mn = 0;
    int n = (r && r->ys_log_probs) ? r->count : 0;
    for (int i = 0; i < n; i++) { sum += r->ys_log_probs[i]; if (i == 0 || r->ys_log_probs[i] < mn) mn = r->ys_log_probs[i]; }
    printf("%s\t%.3f\t%.3f\n", r && r->text ? r->text : "", n ? sum / n : -9.0f, n ? mn : -9.0f);
    fflush(stdout);
    SherpaOnnxDestroyOfflineRecognizerResult(r);
    SherpaOnnxDestroyOfflineStream(s);
    SherpaOnnxFreeWave(w);
  }
  SherpaOnnxDestroyOfflineRecognizer(rec);
  return 0;
}
