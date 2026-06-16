// oscar-stretch — streaming Signalsmith Stretch CLI (constant memory).
//
// Drop-in replacement for the library's bundled cmd/main.cpp, with the SAME
// command-line interface:
//
//   oscar-stretch <in.wav> <out.wav> --time=<ratio> --semitones=<s> [--formant-comp]
//                 [--tonality=<hz>] [--formant-base=<hz>]
//   oscar-stretch -v            # prints the library version
//
//   --time        output/input length ratio (time-stretch factor). 1 = unchanged.
//                 (The Python layer passes 1/tempo, so tempo 0.7 => --time=1.428…)
//   --semitones   pitch shift in semitones (length unaffected).
//   --formant-comp  preserve formants while pitch-shifting (avoid chipmunk/monster).
//
// Why this exists: the bundled CLI loads the ENTIRE decoded song into RAM (input
// + output as double[]), which peaks at hundreds of MB for a full-length song and
// OOM-kills a small (512 MB) instance. Signalsmith Stretch is a block-streaming
// engine, so here we drive it block-by-block and read/write the WAV incrementally
// via libsndfile — memory stays bounded (a few MB) regardless of song length.
//
// The seek / process / flush latency handling mirrors the library author's own
// reference CLI exactly; only the I/O is streamed.

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cmath>
#include <string>
#include <vector>
#include <algorithm>

#include <sndfile.h>
#include "signalsmith-stretch/signalsmith-stretch.h"

using Stretch = signalsmith::stretch::SignalsmithStretch<float>;

static void die(const std::string &m) {
    std::fprintf(stderr, "oscar-stretch: %s\n", m.c_str());
    std::exit(1);
}

// Per-call buffer: channel-major float arrays, indexable as block[c][i] — exactly
// what SignalsmithStretch::process/outputSeek/flush expect from their buffer args.
struct Block {
    std::vector<std::vector<float>> ch;
    Block() {}
    Block(int channels, int n) : ch(channels, std::vector<float>(n, 0.0f)) {}
    float *operator[](int c) { return ch[c].data(); }
    void ensure(int channels, int n) {
        if ((int)ch.size() != channels) ch.assign(channels, std::vector<float>(n, 0.0f));
        for (auto &v : ch) if ((int)v.size() < n) v.resize(n);
    }
};

// Sequential reader over an interleaved-float SNDFILE, zero-padding past EOF.
// Input is consumed strictly left-to-right (seek priming, then the main loop),
// which matches how the reference CLI walks the file.
struct InputReader {
    SNDFILE *snd;
    int channels;
    sf_count_t remaining;  // real frames still available in the file
    std::vector<float> inter;
    InputReader(SNDFILE *s, int ch, sf_count_t frames) : snd(s), channels(ch), remaining(frames) {}

    void read(Block &b, int n) {
        b.ensure(channels, n);
        for (int c = 0; c < channels; ++c)
            std::fill(b.ch[c].begin(), b.ch[c].begin() + n, 0.0f);
        if (n <= 0) return;
        sf_count_t want = std::min<sf_count_t>(n, remaining);
        if (want <= 0) return;
        inter.resize((size_t)want * channels);
        sf_count_t got = sf_readf_float(snd, inter.data(), want);
        if (got < 0) got = 0;
        remaining -= got;
        for (sf_count_t i = 0; i < got; ++i)
            for (int c = 0; c < channels; ++c)
                b.ch[c][(size_t)i] = inter[(size_t)i * channels + c];
    }
};

int main(int argc, char **argv) {
    for (int i = 1; i < argc; ++i)
        if (!std::strcmp(argv[i], "-v") || !std::strcmp(argv[i], "--version")) {
            auto &v = Stretch::version;
            std::printf("%d.%d.%d\n", v[0], v[1], v[2]);
            return 0;
        }

    std::string inPath, outPath;
    double time = 1.0, semitones = 0.0, tonality = 8000.0, formantBase = 100.0;
    bool formantComp = false;
    int blockOverride = 0;  // testing only: force the output block size
    if (const char *env = std::getenv("OSCAR_STRETCH_BLOCK")) blockOverride = std::atoi(env);

    int positional = 0;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto val = [&](const char *key) -> double {
            return std::atof(a.c_str() + std::strlen(key));
        };
        if (a.rfind("--time=", 0) == 0) time = val("--time=");
        else if (a.rfind("--semitones=", 0) == 0) semitones = val("--semitones=");
        else if (a.rfind("--tonality=", 0) == 0) tonality = val("--tonality=");
        else if (a.rfind("--formant-base=", 0) == 0) formantBase = val("--formant-base=");
        else if (a == "--formant-comp") formantComp = true;
        else if (a.rfind("--block=", 0) == 0) blockOverride = (int)val("--block=");
        else if (!a.empty() && a[0] == '-') die("unknown flag: " + a);
        else if (positional == 0) { inPath = a; ++positional; }
        else if (positional == 1) { outPath = a; ++positional; }
        else die("unexpected argument: " + a);
    }
    if (inPath.empty() || outPath.empty())
        die("usage: oscar-stretch <in.wav> <out.wav> --time=<r> --semitones=<s> [--formant-comp]");
    if (time <= 0.0) die("--time must be > 0");

    SF_INFO si;
    std::memset(&si, 0, sizeof(si));
    SNDFILE *in = sf_open(inPath.c_str(), SFM_READ, &si);
    if (!in) die(std::string("cannot open input: ") + sf_strerror(nullptr));
    const int channels = si.channels;
    const int sampleRate = si.samplerate;
    const sf_count_t inFrames = si.frames;
    if (channels < 1 || inFrames < 1) { sf_close(in); die("empty or invalid input audio"); }

    const long long outFrames = (long long)std::llround((double)inFrames * time);
    if (outFrames < 1) { sf_close(in); die("computed output length < 1"); }

    SF_INFO so;
    std::memset(&so, 0, sizeof(so));
    so.samplerate = sampleRate;
    so.channels = channels;
    so.format = SF_FORMAT_WAV | SF_FORMAT_PCM_16;
    SNDFILE *out = sf_open(outPath.c_str(), SFM_WRITE, &so);
    if (!out) { sf_close(in); die(std::string("cannot open output: ") + sf_strerror(nullptr)); }

    Stretch stretch;
    stretch.presetDefault(channels, (float)sampleRate);
    stretch.setTransposeSemitones((float)semitones, tonality / sampleRate);
    stretch.setFormantSemitones(0.0f, formantComp);
    stretch.setFormantBase(formantBase / sampleRate);

    InputReader reader(in, channels, inFrames);
    Block inBlk(channels, 1), outBlk(channels, 1);
    std::vector<float> winter;
    auto writeOut = [&](int n) {
        if (n <= 0) return;
        winter.resize((size_t)n * channels);
        for (int i = 0; i < n; ++i)
            for (int c = 0; c < channels; ++c)
                winter[(size_t)i * channels + c] = outBlk.ch[c][(size_t)i];
        sf_writef_float(out, winter.data(), n);
    };

    // 1) Output-seek priming: feed the first `seekLength` input frames so the next
    //    output samples correspond to the start of the file (mirrors reference CLI).
    const int seekLength = stretch.outputSeekLength(1.0 / time);
    if (seekLength > 0) {
        Block sb(channels, seekLength);
        reader.read(sb, seekLength);
        stretch.outputSeek(sb, seekLength);
    }

    // 2) Main loop: produce `mainOutput` output frames; the remaining interval is
    //    left for flush(). Time-map output->input position the same way the
    //    reference does, then drive process() in blocks at that fixed ratio.
    long long mainOutput = outFrames - stretch.intervalSamples();
    if (mainOutput < 0) mainOutput = 0;
    const long long outputPos = mainOutput + stretch.outputLatency();
    const long long inputPos = (long long)std::llround((double)outputPos / time);
    const long long inputIndex = inputPos + stretch.inputLatency();
    long long mainInput = inputIndex - seekLength;
    if (mainInput < 0) mainInput = 0;

    const int OB = blockOverride > 0 ? blockOverride : 16384;
    long long producedOut = 0, consumedIn = 0;
    while (producedOut < mainOutput) {
        const int ob = (int)std::min<long long>(OB, mainOutput - producedOut);
        // Keep total input:output locked to mainInput:mainOutput (no drift).
        const long long inCumNext = mainOutput > 0
            ? (long long)std::llround((double)(producedOut + ob) * (double)mainInput / (double)mainOutput)
            : mainInput;
        int ib = (int)(inCumNext - consumedIn);
        if (ib < 0) ib = 0;
        reader.read(inBlk, ib);
        outBlk.ensure(channels, ob);
        stretch.process(inBlk, ib, outBlk, ob);
        writeOut(ob);
        producedOut += ob;
        consumedIn += ib;
    }

    // 3) Flush the tail (no further input), avoiding an end-of-file click.
    const long long tail = outFrames - mainOutput;  // == intervalSamples() in practice
    if (tail > 0) {
        outBlk.ensure(channels, (int)tail);
        stretch.flush(outBlk, (int)tail);
        writeOut((int)tail);
    }

    sf_close(in);
    sf_close(out);
    return 0;
}
