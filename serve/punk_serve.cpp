// punk-serve: Punk-Manager's render server (ARCHITECTURE.md 3.4, 4.1).
//
// One process holds one pass's scene in a Hydra render delegate (Punk Ray)
// and keeps it there. The app sends lighting-layer and camera edits over a
// Unix socket; images come back through shared memory (shm.h).
//
// Hydra runs without GL: UsdStage (population mask) -> UsdImaging's scene
// indices -> HdRenderIndex on the delegate -> HdEngine with one task that
// binds render buffers the delegate made as AOVs.
//
// Messages are a 4-byte little-endian length and that many bytes of JSON.
//   to the server:  layer, camera, settings, pause, resume, stop
//   to the client:  hello, image, status
// Every message to the server may carry "editId"; an image names the last
// edit it includes.
#include "shm.h"

#include "pxr/base/gf/matrix4d.h"
#include "pxr/base/gf/rect2i.h"
#include "pxr/base/js/json.h"
#include "pxr/base/plug/registry.h"
#include "pxr/base/tf/diagnostic.h"
#include "pxr/base/tf/stringUtils.h"
#include "pxr/imaging/cameraUtil/framing.h"
#include "pxr/imaging/hd/camera.h"
#include "pxr/imaging/hd/engine.h"
#include "pxr/imaging/hd/pluginRenderDelegateUniqueHandle.h"
#include "pxr/imaging/hd/renderBuffer.h"
#include "pxr/imaging/hd/renderDelegate.h"
#include "pxr/imaging/hd/renderIndex.h"
#include "pxr/imaging/hd/renderPass.h"
#include "pxr/imaging/hd/renderPassState.h"
#include "pxr/imaging/hd/rendererPlugin.h"
#include "pxr/imaging/hd/rendererPluginRegistry.h"
#include "pxr/imaging/hd/rprimCollection.h"
#include "pxr/imaging/hd/task.h"
#include "pxr/imaging/hd/tokens.h"
#include "pxr/usd/sdf/layer.h"
#include "pxr/usd/usd/editContext.h"
#include "pxr/usd/usd/primRange.h"
#include "pxr/usd/usd/stage.h"
#include "pxr/usd/usd/stagePopulationMask.h"
#include "pxr/usd/usdGeom/camera.h"
#include "pxr/usd/usdGeom/metrics.h"
#include "pxr/usd/usdGeom/xformable.h"
#include "pxr/usdImaging/usdImaging/sceneIndices.h"
#include "pxr/usdImaging/usdImaging/stageSceneIndex.h"

#include <atomic>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include <fcntl.h>
#include <poll.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

PXR_NAMESPACE_USING_DIRECTIVE

namespace {

std::atomic<bool> g_stop{false};
const bool g_debug = getenv("PUNK_SERVE_DEBUG") != nullptr;
void OnSignal(int) { g_stop = true; }

double Now()
{
    using namespace std::chrono;
    return duration<double>(steady_clock::now().time_since_epoch()).count();
}

void Log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
void Log(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    fputs("punk-serve: ", stderr);
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
}

// The one task: sync and run the delegate's render pass.
class RenderTask final : public HdTask
{
public:
    RenderTask(HdRenderPassSharedPtr const &pass, HdRenderPassStateSharedPtr const &state,
               TfTokenVector const &tags)
        : HdTask(SdfPath("/punkServe/renderTask")), _pass(pass), _state(state), _tags(tags)
    {
    }
    void Sync(HdSceneDelegate *, HdTaskContext *, HdDirtyBits *dirtyBits) override
    {
        _pass->Sync();
        *dirtyBits = HdChangeTracker::Clean;
    }
    void Prepare(HdTaskContext *, HdRenderIndex *index) override
    {
        _state->Prepare(index->GetResourceRegistry());
    }
    void Execute(HdTaskContext *) override { _pass->Execute(_state, _tags); }
    const TfTokenVector &GetRenderTags() const override { return _tags; }
    bool IsConverged() const override { return _pass->IsConverged(); }

private:
    HdRenderPassSharedPtr _pass;
    HdRenderPassStateSharedPtr _state;
    TfTokenVector _tags;
};

struct Aov {
    std::string name;    // the name in shared memory and in messages
    std::string source;  // the render var's sourceName; empty for Hydra's own AOVs
    std::string type;    // sourceType: "raw" or "lpe"
    HdFormat format = HdFormatFloat32Vec4;
    HdRenderBuffer *buffer = nullptr;
    VtValue clear;
    size_t Components() const { return HdGetComponentCount(format); }
    bool IsInt() const { return HdGetComponentFormat(format) == HdFormatInt32; }
};

constexpr char kSampleCount[] = "punkray:sampleCount";
constexpr double kLongestHold = 3.0;  // seconds an edit waits for the picture of the one before

// "NAME" (one of Hydra's: color, depth, primId, instanceId) or "NAME=SOURCE".
// A source with a light path expression in it ("C.*<L.'key'>") is an lpe.
Aov ParseAov(std::string const &spec)
{
    Aov a;
    const size_t eq = spec.find('=');
    a.name = spec.substr(0, eq);
    a.source = eq == std::string::npos ? std::string() : spec.substr(eq + 1);
    if (a.source.empty()) {
        if (a.name == "depth") {
            a.format = HdFormatFloat32;
            a.clear = VtValue(1.f);
        } else if (a.name == "primId" || a.name == "instanceId") {
            a.format = HdFormatInt32;
            a.clear = VtValue(-1);
        } else {
            a.format = HdFormatFloat32Vec4;
            a.clear = VtValue(GfVec4f(0, 0, 0, 1));
        }
        return a;
    }
    a.type = a.source.find('<') != std::string::npos || a.source.find(".*") != std::string::npos
                 ? "lpe" : "raw";
    const bool scalar = a.source == "Af" || a.source == "Pz" || a.source == "depth" ||
                        a.source == "Oc" || a.source == "punkray:occlusion" || a.source == kSampleCount;
    a.format = scalar ? HdFormatFloat32 : HdFormatFloat32Vec3;
    a.clear = scalar ? VtValue(0.f) : VtValue(GfVec3f(0));
    return a;
}

VtValue SettingFromString(std::string const &s)
{
    if (s == "true" || s == "false")
        return VtValue(s == "true");
    char *end = nullptr;
    const long i = strtol(s.c_str(), &end, 10);
    if (!s.empty() && *end == 0)
        return VtValue(int(i));
    const double d = strtod(s.c_str(), &end);
    if (!s.empty() && *end == 0)
        return VtValue(float(d));
    return VtValue(s);
}

VtValue SettingFromJson(JsValue const &v)
{
    if (v.IsBool())
        return VtValue(v.GetBool());
    if (v.IsInt())
        return VtValue(v.GetInt());
    if (v.IsReal())
        return VtValue(float(v.GetReal()));
    if (v.IsString())
        return VtValue(v.GetString());
    return VtValue();
}

struct Options {
    std::string stage, layer, camera, socketPath, shmName, renderer = "Punk Ray";
    std::vector<std::string> mask, purposes{"render"}, aovs;
    std::vector<std::pair<std::string, std::string>> settings;
    int width = 960, height = 0, dragDivisor = 3;
    double frame = NAN;
};

class Server
{
public:
    explicit Server(Options const &o) : _o(o) {}
    ~Server();
    bool Init();
    int Run();

private:
    bool _OpenStage();
    bool _InitHydra();
    void _SetAovs(std::vector<std::string> specs);
    bool _Allocate();  // render buffers and shared memory for the current size
    bool _MapShm(int capW, int capH);
    void _RenderSize(int *w, int *h) const;
    void _Step();
    void _Publish();
    bool _FirstSampleDone(std::vector<void *> const &maps) const;
    void _PollStats();

    bool _Listen();
    void _Accept();
    void _Read();
    void _Take(JsObject const &msg);
    void _Release();
    bool _AwaitsPicture() const;
    int _CameraHeight() const;
    void _Handle(JsObject const &msg);
    void _Send(JsObject const &msg);
    void _SendHello();
    void _SendStatus(std::string const &state, std::string const &message);
    void _DropClient();

    Options _o;
    UsdStageRefPtr _stage;
    SdfLayerRefPtr _root, _lighting;
    SdfPath _camera;
    double _frame = 0;

    HdPluginRenderDelegateUniqueHandle _delegate;
    std::unique_ptr<HdRenderIndex> _index;
    UsdImagingSceneIndices _sceneIndices;
    HdEngine _engine;
    HdRenderPassSharedPtr _pass;
    HdRenderPassStateSharedPtr _state;
    std::shared_ptr<RenderTask> _task;
    std::string _rendererName;

    std::vector<Aov> _aovs;
    int _width = 0, _height = 0;  // the full size
    int _bufW = 0, _bufH = 0;     // what the buffers hold now (smaller in a drag)
    bool _drag = false, _paused = false;
    bool _dirty = true;           // something changed: run the engine
    bool _layoutChanged = true;   // AOVs or capacity changed: tell the client
    bool _cameraWarned = false;
    bool _announce = false;       // a new client: send an image message for what is there

    // Shared memory.
    std::string _shmName;
    int _shmCount = 0;
    uint8_t *_shm = nullptr;
    size_t _shmSize = 0;
    int _capW = 0, _capH = 0;
    uint64_t _images = 0;
    uint64_t _pendingSum = 0;     // the image seen last time, not shown yet
    bool _sampleDone = false;  // at the last look, every pixel had a sample
    double _heldSince = 0;   // an image with tiles missing is waiting since then

    // Which edit an image includes: an edit is in the image once the delegate
    // has started a render after it and that render has shown pixels.
    uint64_t _lastEdit = 0, _shownEdit = 0;
    uint64_t _sentEdit = 0;   // the one in the last image sent: _shownEdit can be ahead of it
    int _lastEditGeneration = 0, _generation = 0;
    double _lastEditTime = 0, _editStepTime = 0, _lastElapsed = 0, _elapsed = 0;
    bool _hadFirstPixel = false;
    bool _renderOwed = false;  // an edit reached the delegate; its render hasn't started
    bool _editTimed = true;
    int _spp = 0;
    std::string _stageLabel, _device;

    int _listenFd = -1, _clientFd = -1;
    std::string _inbox;
    std::vector<JsObject> _held;   // edits waiting for the last one's first picture
};

Server::~Server()
{
    _task.reset();
    _pass.reset();
    _state.reset();
    if (_delegate)
        for (Aov &a : _aovs)
            if (a.buffer)
                _delegate->DestroyBprim(a.buffer);
    _index.reset();
    _delegate = nullptr;
    if (_shm)
        munmap(_shm, _shmSize);
    if (!_shmName.empty())
        shm_unlink(_shmName.c_str());
    if (_clientFd >= 0)
        close(_clientFd);
    if (_listenFd >= 0) {
        close(_listenFd);
        unlink(_o.socketPath.c_str());
    }
}

bool Server::Init()
{
    if (!_OpenStage() || !_InitHydra())
        return false;
    std::vector<std::string> specs{"color", "alpha=Af", "depth=Pz", "primId"};
    for (std::string const &s : _o.aovs)
        specs.push_back(s);
    _SetAovs(specs);
    if (!_Allocate())
        return false;
    return _o.socketPath.empty() || _Listen();
}

bool Server::_OpenStage()
{
    SdfLayerRefPtr shot = SdfLayer::FindOrOpen(_o.stage);
    if (!shot) {
        Log("can't open %s", _o.stage.c_str());
        return false;
    }
    // The lighting layer over the shot, as the app composes it. The server's
    // copy is anonymous: the file stays the app's, edits arrive as text.
    _root = SdfLayer::CreateAnonymous("punk-serve-root.usda");
    _lighting = SdfLayer::CreateAnonymous("punk-serve-lighting.usda");
    if (!_o.layer.empty()) {
        if (SdfLayerRefPtr file = SdfLayer::FindOrOpen(_o.layer))
            _lighting->TransferContent(file);
        else
            Log("no lighting layer at %s: starting with an empty one", _o.layer.c_str());
    }
    // Stage metadata is read from the root layer only: take the shot's, or
    // its time samples are rescaled to the root's default 24 fps.
    for (TfToken const &key : shot->GetPseudoRoot()->ListInfoKeys()) {
        if (key == SdfFieldKeys->SubLayers || key == SdfFieldKeys->SubLayerOffsets ||
            key == SdfChildrenKeys->PrimChildren)
            continue;
        _root->GetPseudoRoot()->SetInfo(key, shot->GetPseudoRoot()->GetInfo(key));
    }
    _root->SetSubLayerPaths({_lighting->GetIdentifier(), shot->GetIdentifier()});

    UsdStagePopulationMask mask;
    for (std::string const &p : _o.mask)
        if (SdfPath::IsValidPathString(p))
            mask.Add(SdfPath(p));
    _stage = _o.mask.empty() ? UsdStage::Open(_root) : UsdStage::OpenMasked(_root, mask);
    if (!_stage) {
        Log("can't compose %s", _o.stage.c_str());
        return false;
    }
    // What the pass's prims use can lie anywhere in the shot (materials most of
    // all). Not light links: their targets are other passes' geometry. Undefined
    // prims count too: prototypes are often kept under an "over".
    if (!_o.mask.empty())
        _stage->ExpandPopulationMask(UsdPrimIsActive && UsdPrimIsLoaded, [](UsdRelationship const &rel) {
            const std::string name = rel.GetName().GetString();
            for (const char *used : {"material:binding", "prototypes", "skel:", "field:"})
                if (TfStringStartsWith(name, used))
                    return true;
            return false;
        });
    _frame = std::isnan(_o.frame) ? (_stage->HasAuthoredTimeCodeRange()
                                         ? _stage->GetStartTimeCode() : 0.0)
                                  : _o.frame;
    if (!_o.camera.empty())
        _camera = SdfPath(_o.camera);
    else
        for (UsdPrim const &prim : _stage->Traverse())
            if (prim.IsA<UsdGeomCamera>()) {
                _camera = prim.GetPath();
                break;
            }
    UsdGeomCamera cam(_stage->GetPrimAtPath(_camera));
    if (!cam) {
        Log("camera %s is not on the stage (is it in the mask?)", _camera.GetText());
        return false;
    }
    _width = std::max(16, _o.width);
    _height = _o.height > 0 ? _o.height : _CameraHeight();
    return true;
}

bool Server::_InitHydra()
{
    HdRendererPluginRegistry &registry = HdRendererPluginRegistry::GetInstance();
    HfPluginDescVector descs;
    registry.GetPluginDescs(&descs);
    TfToken id;
    std::string known;
    for (HfPluginDesc const &d : descs) {
        known += (known.empty() ? "" : ", ") + d.displayName;
        if (d.displayName == _o.renderer || d.id == _o.renderer) {
            id = d.id;
            _rendererName = d.displayName;
        }
    }
    if (id.IsEmpty()) {
        Log("no renderer named \"%s\" (found: %s). Is its plugin folder in "
            "PXR_PLUGINPATH_NAME?", _o.renderer.c_str(), known.c_str());
        return false;
    }
    HdRenderSettingsMap settings;
    for (auto const &kv : _o.settings)
        settings[TfToken(kv.first)] = SettingFromString(kv.second);
    _delegate = registry.CreateRenderDelegate(id, settings);
    if (!_delegate) {
        Log("the %s plugin made no render delegate", _rendererName.c_str());
        return false;
    }
    // CreateRenderDelegate's settings are the initial ones; a delegate that
    // names its settings (pbrt:...) takes them through SetRenderSetting.
    for (auto const &kv : settings)
        _delegate->SetRenderSetting(kv.first, kv.second);
    _index.reset(HdRenderIndex::New(_delegate.Get(), HdDriverVector(), "punk-serve",
                                    "punk-serve"));
    if (!_index) {
        Log("no render index");
        return false;
    }
    UsdImagingCreateSceneIndicesInfo info;
    info.stage = _stage;
    _sceneIndices = UsdImagingCreateSceneIndices(info);
    _sceneIndices.stageSceneIndex->SetTime(UsdTimeCode(_frame));
    _index->InsertSceneIndex(_sceneIndices.finalSceneIndex, SdfPath::AbsoluteRootPath());

    TfTokenVector tags{HdRenderTagTokens->geometry};
    for (std::string const &p : _o.purposes)
        if (!p.empty() && p != "default")
            tags.push_back(TfToken(p));
    _pass = _delegate->CreateRenderPass(
        _index.get(), HdRprimCollection(HdTokens->geometry,
                                        HdReprSelector(HdReprTokens->smoothHull)));
    _state = _delegate->CreateRenderPassState();
    _task = std::make_shared<RenderTask>(_pass, _state, tags);
    return true;
}

void Server::_SetAovs(std::vector<std::string> specs)
{
    // Always last, see _FirstSampleDone.
    if (_rendererName == "Punk Ray") {
        specs.resize(std::min(specs.size(), size_t(PUNK_SHM_MAX_AOVS) - 1));
        specs.push_back(std::string("samples=") + kSampleCount);
    }
    for (Aov &a : _aovs)
        if (a.buffer)
            _delegate->DestroyBprim(a.buffer);
    _aovs.clear();
    for (std::string const &spec : specs) {
        Aov a = ParseAov(spec);
        bool dup = a.name.empty();
        for (Aov const &b : _aovs)
            dup |= b.name == a.name;
        if (dup || _aovs.size() >= PUNK_SHM_MAX_AOVS || a.name.size() >= 40)
            continue;
        a.buffer = static_cast<HdRenderBuffer *>(_delegate->CreateBprim(
            HdPrimTypeTokens->renderBuffer, SdfPath("/punkServe/aov" +
                                                    std::to_string(_aovs.size()))));
        if (a.buffer)
            _aovs.push_back(a);
    }
    _bufW = _bufH = 0;
    _capW = _capH = 0;  // a new table: a new file
}

void Server::_RenderSize(int *w, int *h) const
{
    const int div = _drag ? std::max(1, _o.dragDivisor) : 1;
    *w = std::max(16, _width / div);
    *h = std::max(16, _height / div);
}

bool Server::_MapShm(int capW, int capH)
{
    if (_shm)
        munmap(_shm, _shmSize);
    if (!_shmName.empty())
        shm_unlink(_shmName.c_str());
    _shm = nullptr;
    _shmName = _o.shmName + "-" + std::to_string(++_shmCount);
    size_t size = PUNK_SHM_DATA_START;
    std::vector<size_t> offsets;
    for (Aov const &a : _aovs) {
        offsets.push_back(size);
        size += (size_t(capW) * capH * a.Components() * 4 + 4095) / 4096 * 4096;
    }
    const int fd = shm_open(_shmName.c_str(), O_CREAT | O_RDWR | O_TRUNC, 0600);
    if (fd < 0 || ftruncate(fd, off_t(size)) != 0) {
        Log("shared memory %s: %s", _shmName.c_str(), strerror(errno));
        if (fd >= 0)
            close(fd);
        return false;
    }
    void *p = mmap(nullptr, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED) {
        Log("mmap %s: %s", _shmName.c_str(), strerror(errno));
        return false;
    }
    _shm = static_cast<uint8_t *>(p);
    _shmSize = size;
    _capW = capW;
    _capH = capH;
    auto *h = reinterpret_cast<PunkShmHeader *>(_shm);
    memcpy(h->magic, PUNK_SHM_MAGIC, 8);
    h->version = PUNK_SHM_VERSION;
    h->headerSize = PUNK_SHM_DATA_START;
    h->capWidth = capW;
    h->capHeight = capH;
    h->numAovs = uint32_t(_aovs.size());
    h->flags = 1;
    auto *table = reinterpret_cast<PunkShmAov *>(_shm + sizeof(PunkShmHeader));
    for (size_t i = 0; i < _aovs.size(); ++i) {
        strncpy(table[i].name, _aovs[i].name.c_str(), sizeof(table[i].name) - 1);
        table[i].format = _aovs[i].IsInt() ? PUNK_SHM_INT32 : PUNK_SHM_FLOAT32;
        table[i].components = uint32_t(_aovs[i].Components());
        table[i].offset = offsets[i];
    }
    _layoutChanged = true;
    return true;
}

bool Server::_Allocate()
{
    int w, h;
    _RenderSize(&w, &h);
    if (w == _bufW && h == _bufH)
        return true;
    for (Aov &a : _aovs)
        if (!a.buffer->Allocate(GfVec3i(w, h, 1), a.format, false)) {
            Log("can't allocate %dx%d for %s", w, h, a.name.c_str());
            return false;
        }
    _bufW = w;
    _bufH = h;
    if (_width > _capW || _height > _capH)
        if (!_MapShm(std::max(_width, _capW), std::max(_height, _capH)))
            return false;
    HdRenderPassAovBindingVector bindings;
    for (Aov const &a : _aovs) {
        HdRenderPassAovBinding b;
        b.aovName = TfToken(a.name);
        b.renderBuffer = a.buffer;
        b.clearValue = a.clear;
        if (!a.source.empty()) {
            b.aovSettings[TfToken("sourceName")] = VtValue(a.source);
            b.aovSettings[TfToken("sourceType")] = VtValue(TfToken(a.type));
        }
        bindings.push_back(b);
    }
    _state->SetAovBindings(bindings);
    _state->SetFraming(CameraUtilFraming(GfRect2i(GfVec2i(0, 0), w, h)));
    _dirty = true;
    return true;
}

void Server::_PollStats()
{
    const VtDictionary stats = _delegate->GetRenderStats();
    auto number = [&](const char *key, double def) {
        auto it = stats.find(key);
        if (it == stats.end())
            return def;
        VtValue v = VtValue::Cast<double>(it->second);
        return v.IsEmpty() ? def : v.UncheckedGet<double>();
    };
    _elapsed = number("totalClockTime", 0.0);
    // The first-pixel time belongs to this render when it is within its clock.
    const bool firstPixel = stats.count("time_to_first_pixel") != 0 &&
                            number("time_to_first_pixel", 0.0) <= _elapsed + 1e-3;
    const bool converged = _task->IsConverged();
    // A new render: its clock started again, or its first pixels are owed
    // again. "No longer converged" isn't enough: the delegate says that as soon
    // as it has a change, but starts renders at most every 0.1 s, and until
    // then the buffers hold the image from before the edit.
    // These numbers are read after the engine copied the image: pixels that
    // came in between are in the stats but not in the buffers. Only a first
    // pixel that this render already had at the last look is in them.
    bool inBuffers = firstPixel && _hadFirstPixel;
    if (_elapsed + 1e-4 < _lastElapsed || (_hadFirstPixel && !firstPixel)) {
        ++_generation;
        _renderOwed = false;
        inBuffers = false;
        // The delegate leaves an AOV's buffer as it was until the new render
        // sends some of it: the old counts would say "complete" for an image
        // with one tile in it.
        _sampleDone = false;
        if (!_aovs.empty() && _aovs.back().source == kSampleCount)
            if (void *count = _aovs.back().buffer->Map()) {
                memset(count, 0, size_t(_bufW) * _bufH * 4);
                _aovs.back().buffer->Unmap();
            }
    }
    _lastElapsed = _elapsed;
    _hadFirstPixel = firstPixel;
    if ((inBuffers || converged) && _generation > _lastEditGeneration)
        _shownEdit = _lastEdit;
    const double total = number("samples_per_pixel", 0.0);
    _spp = int(std::floor(number("fractionDone", 0.0) * total + 1e-6));
    std::string label;
    if (auto it = stats.find("rendererStage"); it != stats.end() && it->second.IsHolding<std::string>())
        label = it->second.UncheckedGet<std::string>();
    if (auto it = stats.find("pbrt:device"); it != stats.end() && it->second.IsHolding<std::string>())
        _device = it->second.UncheckedGet<std::string>();
    if (label != _stageLabel) {
        _stageLabel = label;
        _SendStatus(label == "Failed" ? "error" : converged ? "done" : "rendering", label);
    }
}

void Server::_Step()
{
    if (!_Allocate()) {
        g_stop = true;
        return;
    }
    const HdCamera *cam = static_cast<const HdCamera *>(
        _index->GetSprim(HdPrimTypeTokens->camera, _camera));
    if (!cam) {
        if (!_cameraWarned)
            Log("camera %s is not in the render index. Houdini's USD has its Hydra camera "
                "adapter in $HFS/houdini/dso/usd_plugins: is that in PXR_PLUGINPATH_NAME?",
                _camera.GetText());
        _cameraWarned = true;
        _SendStatus("error", "camera " + _camera.GetString() + " is not in the scene");
        _dirty = false;
        return;
    }
    _state->SetCamera(cam);
    HdTaskSharedPtrVector tasks{_task};
    if (g_debug && _dirty)
        Log("execute...");
    const bool wasConverged = _task->IsConverged();
    _engine.Execute(_index.get(), &tasks);
    if (g_debug && _dirty)
        Log("...executed, converged %d", int(_task->IsConverged()));
    const bool wasDirty = _dirty;
    _dirty = false;
    // A finished render that isn't finished any more: the edit does change the
    // image, and a render with it will come, however long that takes.
    if (wasDirty && wasConverged && !_task->IsConverged())
        _renderOwed = true;
    const int generation = _generation;
    _PollStats();
    // An edit the renderer has nothing to do for (a comment, a pass's
    // definition) starts no render: it is in the image that is already
    // there, if that one is finished. While one is rendering there is no
    // telling but time: the delegate starts a render at most 0.1 s after a
    // change, and a busy machine needs longer to get it going.
    if (wasDirty && _shownEdit != _lastEdit && _editStepTime == 0)
        _editStepTime = Now();
    if (_shownEdit != _lastEdit && _generation == _lastEditGeneration && _editStepTime != 0 &&
        (_task->IsConverged() || (!_renderOwed && Now() - _editStepTime > 1.0)))
        _shownEdit = _lastEdit;
    if (g_debug && generation != _generation)
        Log("render %d started %.1f ms after edit %llu", _generation,
            1000.0 * (Now() - _lastEditTime), (unsigned long long)_lastEdit);
    _Publish();
}

// Whether every pixel has a sample. The count is asked for last, and pbrt sends
// a tile's channels in order, so then every tile of every AOV is here too.
// Nothing else says so: pbrt sends by the clock, also in the middle of the first
// sample, and leaves out tiles that are all zero.
bool Server::_FirstSampleDone(std::vector<void *> const &maps) const
{
    if (_aovs.empty() || _aovs.back().source != kSampleCount || !maps.back())
        return true;  // another renderer: no way to know
    const auto *count = static_cast<const float *>(maps.back());
    const size_t np = size_t(_bufW) * _bufH;
    for (size_t i = 0; i < np; ++i)
        if (!(count[i] > 0))
            return false;
    return true;
}

void Server::_Publish()
{
    // Nothing to show before the first render's first pixels: the buffers
    // hold their clear values.
    if (_images == 0 && !_hadFirstPixel)
        return;
    const size_t np = size_t(_bufW) * _bufH;
    auto *h = reinterpret_cast<PunkShmHeader *>(_shm);
    auto *table = reinterpret_cast<PunkShmAov *>(_shm + sizeof(PunkShmHeader));
    std::vector<void *> maps(_aovs.size(), nullptr);
    bool changed = h->width != uint32_t(_bufW) || h->height != uint32_t(_bufH);
    for (size_t i = 0; i < _aovs.size(); ++i) {
        maps[i] = _aovs[i].buffer->Map();
        if (!changed && maps[i])
            changed = memcmp(_shm + table[i].offset, maps[i], np * _aovs[i].Components() * 4) != 0;
    }
    const bool converged = _task->IsConverged();
    // The renderer's update arrives tile by tile, over a new render's cleared
    // image. Show it once it has stopped changing from one look to the next
    // (a few ms), not half-way.
    if (changed && !converged) {
        uint64_t sum = 0;
        for (size_t i = 0; i < _aovs.size(); ++i) {
            if (!maps[i])
                continue;
            const size_t rowBytes = size_t(_bufW) * _aovs[i].Components() * 4;
            const auto *p = static_cast<const uint8_t *>(maps[i]);
            for (int y = 0; y < _bufH; y += 4) {  // tiles are taller than 4 rows
                const uint8_t *row = p + size_t(y) * rowBytes;
                for (size_t x = 0; x + 8 <= rowBytes; x += 8) {
                    uint64_t v;
                    memcpy(&v, row + x, 8);
                    sum = sum * 1099511628211ull + v;
                }
            }
        }
        bool settled = sum == _pendingSum;
        _pendingSum = sum;
        // The engine copies the color before the count, so the count can be
        // newer: it has to be complete at the last look too. A first sample that
        // takes very long is shown as far as it is, and so is the first image.
        const bool done = _FirstSampleDone(maps), both = done && _sampleDone;
        _sampleDone = done;
        if (!both && _images > 0) {
            if (_heldSince == 0)
                _heldSince = Now();
            settled = settled && Now() - _heldSince > 3.0;
        }
        if (!settled) {
            for (size_t i = 0; i < _aovs.size(); ++i)
                if (maps[i])
                    _aovs[i].buffer->Unmap();
            return;
        }
    }
    _heldSince = 0;
    // The same pixels can still be news: the edit they belong to, or the end.
    const bool news = changed || _announce || h->editId != _shownEdit ||
                      h->converged != uint32_t(converged);
    _announce = false;
    if (news) {
        auto *seq = reinterpret_cast<std::atomic<uint64_t> *>(&h->seq);
        seq->fetch_add(1, std::memory_order_acq_rel);  // odd: being written
        if (changed)
            for (size_t i = 0; i < _aovs.size(); ++i)
                if (maps[i])
                    memcpy(_shm + table[i].offset, maps[i], np * _aovs[i].Components() * 4);
        h->width = _bufW;
        h->height = _bufH;
        h->editId = _sentEdit = _shownEdit;
        h->spp = _spp;
        h->converged = converged;
        h->seconds = _elapsed;
        h->images = ++_images;
        const uint64_t now = seq->fetch_add(1, std::memory_order_acq_rel) + 1;

        JsObject msg;
        msg["type"] = JsValue("image");
        msg["seq"] = JsValue(now);
        msg["shm"] = JsValue(_shmName);
        msg["width"] = JsValue(_bufW);
        msg["height"] = JsValue(_bufH);
        msg["spp"] = JsValue(_spp);
        msg["editId"] = JsValue(_shownEdit);
        msg["converged"] = JsValue(converged);
        msg["seconds"] = JsValue(_elapsed);
        if (_shownEdit == _lastEdit && _lastEdit != 0 && !_editTimed) {
            // Once per edit: from the message's arrival to its first image.
            msg["editMs"] = JsValue(1000.0 * (Now() - _lastEditTime));
            _editTimed = true;
        }
        _Send(msg);
    }
    for (size_t i = 0; i < _aovs.size(); ++i)
        if (maps[i])
            _aovs[i].buffer->Unmap();
}

bool Server::_Listen()
{
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    if (_o.socketPath.size() >= sizeof(addr.sun_path)) {
        Log("socket path too long: %s", _o.socketPath.c_str());
        return false;
    }
    strcpy(addr.sun_path, _o.socketPath.c_str());
    unlink(_o.socketPath.c_str());
    _listenFd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (_listenFd < 0 || bind(_listenFd, reinterpret_cast<sockaddr *>(&addr), sizeof(addr)) != 0 ||
        listen(_listenFd, 1) != 0) {
        Log("socket %s: %s", _o.socketPath.c_str(), strerror(errno));
        return false;
    }
    chmod(_o.socketPath.c_str(), 0600);
    return true;
}

void Server::_Accept()
{
    const int fd = accept4(_listenFd, nullptr, nullptr, SOCK_CLOEXEC);
    if (fd < 0)
        return;
    _DropClient();  // one client: the newest
    _clientFd = fd;
    _SendHello();
    // A new client counts its edits from 1, and gets the image as it stands.
    _lastEdit = _shownEdit = _sentEdit = 0;
    _editTimed = true;
    _announce = true;
    _dirty = true;
}

void Server::_DropClient()
{
    if (_clientFd >= 0)
        close(_clientFd);
    _clientFd = -1;
    _inbox.clear();
    _held.clear();
}

void Server::_Send(JsObject const &msg)
{
    if (_clientFd < 0)
        return;
    const std::string text = JsWriteToString(JsValue(msg));
    const uint32_t n = uint32_t(text.size());
    std::string out(reinterpret_cast<const char *>(&n), 4);
    out += text;
    size_t sent = 0;
    while (sent < out.size()) {
        const ssize_t r = send(_clientFd, out.data() + sent, out.size() - sent, MSG_NOSIGNAL);
        if (r <= 0) {
            if (r < 0 && errno == EINTR)
                continue;
            _DropClient();
            return;
        }
        sent += size_t(r);
    }
}

void Server::_SendHello()
{
    JsObject msg;
    msg["type"] = JsValue("hello");
    msg["version"] = JsValue(PUNK_SHM_VERSION);
    msg["renderer"] = JsValue(_rendererName);
    msg["pid"] = JsValue(int(getpid()));
    msg["shm"] = JsValue(_shmName);
    msg["width"] = JsValue(_width);
    msg["height"] = JsValue(_height);
    msg["camera"] = JsValue(_camera.GetString());
    msg["frame"] = JsValue(_frame);
    // For a client that tumbles: where the camera is now, and which way is up.
    const GfMatrix4d cam = UsdGeomXformable(_stage->GetPrimAtPath(_camera))
                               .ComputeLocalToWorldTransform(UsdTimeCode(_frame));
    JsArray m;
    for (int i = 0; i < 16; ++i)
        m.push_back(JsValue(cam.data()[i]));
    msg["cameraMatrix"] = JsValue(m);
    msg["upAxis"] = JsValue(UsdGeomGetStageUpAxis(_stage).GetString());
    JsArray aovs;
    for (Aov const &a : _aovs) {
        JsObject o;
        o["name"] = JsValue(a.name);
        o["source"] = JsValue(a.source);
        o["components"] = JsValue(int(a.Components()));
        o["format"] = JsValue(a.IsInt() ? "int32" : "float32");
        aovs.push_back(JsValue(o));
    }
    msg["aovs"] = JsValue(aovs);
    _Send(msg);
    _layoutChanged = false;
}

void Server::_SendStatus(std::string const &state, std::string const &message)
{
    JsObject msg;
    msg["type"] = JsValue("status");
    msg["state"] = JsValue(state);
    msg["message"] = JsValue(message);
    if (!_device.empty())
        msg["device"] = JsValue(_device);  // what the renderer says it runs on
    _Send(msg);
}

void Server::_Read()
{
    char buf[65536];
    const ssize_t r = recv(_clientFd, buf, sizeof(buf), 0);
    if (r == 0 || (r < 0 && errno != EINTR && errno != EAGAIN)) {
        _DropClient();
        return;
    }
    if (r > 0)
        _inbox.append(buf, size_t(r));
    while (_inbox.size() >= 4) {
        uint32_t n;
        memcpy(&n, _inbox.data(), 4);
        if (n > (64u << 20)) {
            Log("a message of %u bytes: dropping the client", n);
            _DropClient();
            return;
        }
        if (_inbox.size() < 4 + size_t(n))
            break;
        JsParseError err;
        const JsValue v = JsParseString(_inbox.substr(4, n), &err);
        _inbox.erase(0, 4 + size_t(n));
        if (!v.IsObject()) {
            _SendStatus("error", "not a JSON object: " + err.reason);
            continue;
        }
        _Take(v.GetJsObject());
        if (_clientFd < 0)
            return;
    }
}

// The picture's height with the camera's aperture, at the width there is.
int Server::_CameraHeight() const
{
    float h = 0, v = 0;
    const UsdGeomCamera cam(_stage->GetPrimAtPath(_camera));
    cam.GetHorizontalApertureAttr().Get(&h, UsdTimeCode(_frame));
    cam.GetVerticalApertureAttr().Get(&v, UsdTimeCode(_frame));
    return std::max(16, h > 0 && v > 0 ? int(std::lround(_width * double(v) / h)) : _width * 9 / 16);
}

// Has the last edit's first picture still to come?
bool Server::_AwaitsPicture() const
{
    return !_paused && _sentEdit != _lastEdit && Now() - _lastEditTime < kLongestHold;
}

// The renderer starts again at every edit. When its first picture takes longer
// than the next edit, as in a drag on a heavy scene, none would ever come: so
// camera moves and layers wait for it, and only the newest of each is kept.
// Everything else (the end of a drag, settings) goes in at once, after them.
void Server::_Take(JsObject const &msg)
{
    auto it = msg.find("type");
    const std::string t = it != msg.end() && it->second.IsString() ? it->second.GetString() : "";
    const bool camera = t == "camera", layer = t == "layer";
    if ((camera || layer) && (_AwaitsPicture() || !_held.empty())) {
        JsObject next = msg;
        for (auto h = _held.begin(); h != _held.end(); ++h)
            if ((*h)["type"] == msg.at("type")) {
                if (camera)   // a message can have only some of a camera's fields
                    next.insert(h->begin(), h->end());
                _held.erase(h);
                break;
            }
        _held.push_back(next);
        return;
    }
    _Release();
    _Handle(msg);
}

void Server::_Release()
{
    std::vector<JsObject> held;
    held.swap(_held);
    for (JsObject const &msg : held)
        _Handle(msg);
}

void Server::_Handle(JsObject const &msg)
{
    auto get = [&](const char *key) -> const JsValue * {
        auto it = msg.find(key);
        return it == msg.end() ? nullptr : &it->second;
    };
    const JsValue *type = get("type");
    const std::string t = type && type->IsString() ? type->GetString() : std::string();
    bool edit = false;

    if (t == "layer") {
        const JsValue *usda = get("usda");
        if (!usda || !usda->IsString() || !_lighting->ImportFromString(usda->GetString())) {
            _SendStatus("error", "layer: the text isn't a USD layer; the last one stays");
            return;
        }
        _sceneIndices.stageSceneIndex->ApplyPendingUpdates();
        edit = true;
    } else if (t == "camera") {
        if (const JsValue *path = get("path"); path && path->IsString()) {
            const SdfPath p(path->GetString());
            if (!UsdGeomCamera(_stage->GetPrimAtPath(p))) {
                _SendStatus("error", "camera " + p.GetString() + " is not on the stage");
                return;
            }
            if (_camera != p) {
                _camera = p;
                if (_o.height <= 0)
                    _height = _CameraHeight();
                if (!_Allocate()) {
                    g_stop = true;
                    return;
                }
                if (_layoutChanged)
                    _SendHello();
            }
        }
        // A free camera for tumbling: a transform over the camera prim in the
        // session layer. No matrix: back to the prim's own.
        if (const JsValue *m = get("matrix")) {
            UsdEditContext ctx(_stage, _stage->GetSessionLayer());
            if (m->IsArray() && m->GetJsArray().size() == 16) {
                GfMatrix4d mat;
                for (int i = 0; i < 16; ++i)
                    mat.data()[i] = m->GetJsArray()[i].GetReal();
                UsdGeomXformable xf(_stage->GetPrimAtPath(_camera));
                xf.MakeMatrixXform().Set(mat);
                xf.SetResetXformStack(true);
            } else
                _stage->GetSessionLayer()->Clear();
        }
        if (const JsValue *attrs = get("attrs"); attrs && attrs->IsObject()) {
            UsdEditContext ctx(_stage, _stage->GetSessionLayer());
            const UsdPrim prim = _stage->GetPrimAtPath(_camera);
            for (auto const &kv : attrs->GetJsObject())
                if (UsdAttribute a = prim.GetAttribute(TfToken(kv.first)))
                    if (kv.second.IsReal() || kv.second.IsInt())
                        a.Set(float(kv.second.GetReal()));
        }
        _sceneIndices.stageSceneIndex->ApplyPendingUpdates();
        edit = true;
    } else if (t == "settings") {
        if (const JsValue *v = get("aovs"); v && v->IsArray()) {
            std::vector<std::string> specs{"color", "alpha=Af", "depth=Pz", "primId"};
            for (JsValue const &s : v->GetJsArray())
                if (s.IsString())
                    specs.push_back(s.GetString());
            _SetAovs(specs);
        }
        if (const JsValue *v = get("width"); v && v->IsInt())
            _width = std::max(16, v->GetInt());
        if (const JsValue *v = get("height"); v && v->IsInt())
            _height = std::max(16, v->GetInt());
        if (const JsValue *v = get("drag"); v && v->IsBool())
            _drag = v->GetBool();
        if (const JsValue *v = get("frame"); v && (v->IsReal() || v->IsInt())) {
            _frame = v->GetReal();
            _sceneIndices.stageSceneIndex->SetTime(UsdTimeCode(_frame));
        }
        if (const JsValue *v = get("renderSettings"); v && v->IsObject())
            for (auto const &kv : v->GetJsObject())
                if (VtValue val = SettingFromJson(kv.second); !val.IsEmpty())
                    _delegate->SetRenderSetting(TfToken(kv.first), val);
        if (!_Allocate()) {
            g_stop = true;
            return;
        }
        if (_layoutChanged)
            _SendHello();
        edit = true;
    } else if (t == "pause" || t == "resume") {
        _paused = t == "pause";
        if (_delegate->IsPauseSupported())
            _paused ? _delegate->Pause() : _delegate->Resume();
        _SendStatus(_paused ? "paused" : "rendering", "");
    } else if (t == "stop") {
        g_stop = true;
    } else {
        _SendStatus("error", "unknown message type \"" + t + "\"");
        return;
    }
    if (g_debug)
        Log("message %s: edit %d, generation %d, converged %d", t.c_str(), int(edit), _generation,
            int(_task->IsConverged()));
    if (edit) {
        _dirty = true;
        if (const JsValue *id = get("editId"); id && id->IsInt()) {
            _lastEdit = id->GetUInt64();
            _lastEditGeneration = _generation;
            _lastEditTime = Now();
            _editStepTime = 0;
            _editTimed = false;
        }
    }
}

int Server::Run()
{
    Log("%s, %dx%d, camera %s, frame %g, image in /dev/shm%s%s%s", _rendererName.c_str(),
        _width, _height, _camera.GetText(), _frame, _shmName.c_str(),
        _o.socketPath.empty() ? "" : ", socket ", _o.socketPath.c_str());
    while (!g_stop) {
        const bool busy = !_held.empty() || (!_paused && (_dirty || !_task->IsConverged()));
        pollfd fds[2];
        int n = 0;
        if (_listenFd >= 0)
            fds[n++] = {_listenFd, POLLIN, 0};
        if (_clientFd >= 0)
            fds[n++] = {_clientFd, POLLIN, 0};
        // Rendering: look for a new image every few ms. Idle: wait for a message.
        const int r = poll(fds, nfds_t(n), busy ? 3 : 200);
        if (r > 0)
            for (int i = 0; i < n; ++i) {
                if (!(fds[i].revents & (POLLIN | POLLHUP | POLLERR)))
                    continue;
                if (fds[i].fd == _listenFd)
                    _Accept();
                else if (fds[i].fd == _clientFd)
                    _Read();
            }
        if (!_held.empty() && !_AwaitsPicture())
            _Release();
        if (!g_stop && !_paused && (_dirty || !_task->IsConverged()))
            _Step();
    }
    return 0;
}

void Usage()
{
    fputs("usage: punk-serve --stage SHOT [--layer LIGHTING.usda] [--mask /a,/b] [--camera /cam]\n"
          "                  [--width W] [--height H] [--frame F] [--purposes render,proxy]\n"
          "                  [--renderer NAME] [--setting KEY=VALUE]... [--aov NAME=SOURCE]...\n"
          "                  [--socket PATH] [--shm NAME] [--drag-divisor N] [--keep-running]\n"
          "Normally started by `punk-manager serve`.\n", stderr);
}

std::vector<std::string> Split(std::string const &s)
{
    std::vector<std::string> out;
    for (std::string const &p : TfStringSplit(s, ","))
        if (!p.empty())
            out.push_back(p);
    return out;
}

}  // namespace

int main(int argc, char **argv)
{
    Options o;
    bool keepRunning = false;
    for (int i = 1; i < argc; ++i) {
        const std::string a = argv[i];
        auto next = [&]() -> std::string {
            if (i + 1 >= argc) {
                Usage();
                exit(2);
            }
            return argv[++i];
        };
        if (a == "--stage") o.stage = next();
        else if (a == "--layer") o.layer = next();
        else if (a == "--mask") o.mask = Split(next());
        else if (a == "--camera") o.camera = next();
        else if (a == "--width") o.width = atoi(next().c_str());
        else if (a == "--height") o.height = atoi(next().c_str());
        else if (a == "--frame") o.frame = atof(next().c_str());
        else if (a == "--purposes") o.purposes = Split(next());
        else if (a == "--renderer") o.renderer = next();
        else if (a == "--socket") o.socketPath = next();
        else if (a == "--shm") o.shmName = next();
        else if (a == "--drag-divisor") o.dragDivisor = atoi(next().c_str());
        else if (a == "--aov") o.aovs.push_back(next());
        else if (a == "--keep-running") keepRunning = true;
        else if (a == "--setting") {
            const std::string kv = next();
            const size_t eq = kv.find('=');
            if (eq == std::string::npos) {
                Usage();
                return 2;
            }
            o.settings.emplace_back(kv.substr(0, eq), kv.substr(eq + 1));
        } else {
            Usage();
            return 2;
        }
    }
    if (o.stage.empty()) {
        Usage();
        return 2;
    }
    if (o.shmName.empty())
        o.shmName = "/punk-serve-" + std::to_string(getpid());
    // A server belongs to the app that started it.
    if (!keepRunning)
        prctl(PR_SET_PDEATHSIG, SIGTERM);
    signal(SIGINT, OnSignal);
    signal(SIGTERM, OnSignal);
    signal(SIGPIPE, SIG_IGN);

    int rc = 1;
    {
        Server server(o);
        if (server.Init())
            rc = server.Run();
    }
    return rc;
}
