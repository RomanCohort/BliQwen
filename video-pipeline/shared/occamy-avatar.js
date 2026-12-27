/* Shared Occamy pose renderer.
 * This is intentionally a pose-image engine, not a Live2D/Cubism adapter.
 * It exposes the cross-writer contract at window.OccamyAvatar.create().
 */
(function (root, factory) {
  var api = factory(root);
  if (typeof module === 'object' && module.exports) { module.exports = api; }
  root.OccamyAvatar = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  var POSE_KEYS = [
    'default', 'greeting', 'explaining', 'thinking', 'proud-wink',
    'reading', 'surprised', 'shy', 'closed-eye-smile', 'pouting', 'tea'
  ];
  var EMOTIONS = {
    greeting: 'greeting', welcome: 'greeting', hello: 'greeting',
    explaining: 'explaining', explain: 'explaining', lecture: 'explaining',
    thinking: 'thinking', curious: 'thinking', reading: 'reading',
    excited: 'proud-wink', proud: 'proud-wink', wink: 'proud-wink',
    surprised: 'surprised', surprise: 'surprised',
    shy: 'shy', embarrassed: 'shy',
    calm: 'closed-eye-smile', happy: 'closed-eye-smile', smile: 'closed-eye-smile',
    angry: 'pouting', sad: 'pouting', pouting: 'pouting',
    tea: 'tea',
    '招呼': 'greeting', '讲解': 'explaining', '思考': 'thinking',
    '得意': 'proud-wink', '阅读': 'reading', '惊讶': 'surprised',
    '害羞': 'shy', '抱怨': 'pouting', '端茶': 'tea'
  };
  POSE_KEYS.forEach(function (pose) { EMOTIONS[pose] = pose; });

  function fail(code, message) {
    var error = new Error(message);
    error.code = code;
    return error;
  }

  function clamp(value, min, max) {
    value = Number(value);
    if (!isFinite(value)) { return min; }
    return Math.max(min, Math.min(max, value));
  }

  function originOf(url) {
    return url.protocol + '//' + url.host;
  }

  function assertSameOrigin(url) {
    var loc = root.location;
    if (loc && loc.origin && originOf(url) !== loc.origin) {
      throw fail('CROSS_ORIGIN', 'asset URL must stay on the current origin');
    }
  }

  function assetUrl(raw, manifestUrl) {
    if (typeof raw !== 'string' || !raw || raw.length > 240) {
      throw fail('BAD_ASSET_PATH', 'asset path is missing or too long');
    }
    if (/[\\?#\u0000-\u001f]/.test(raw) || /^[a-z][a-z0-9+.-]*:/i.test(raw) ||
        raw.charAt(0) === '/' || raw.slice(0, 2) === '//') {
      throw fail('BAD_ASSET_PATH', 'asset path must be a plain relative path');
    }
    var parts = raw.split('/');
    for (var i = 0; i < parts.length; i++) {
      if (!parts[i] || parts[i] === '.' || parts[i] === '..') {
        throw fail('BAD_ASSET_PATH', 'asset path contains an unsafe segment');
      }
    }
    var resolved = new URL(raw, manifestUrl);
    assertSameOrigin(resolved);
    var base = new URL('.', manifestUrl);
    if (resolved.pathname.indexOf(base.pathname) !== 0) {
      throw fail('ASSET_ESCAPE', 'asset path escapes the manifest directory');
    }
    return resolved;
  }

  function loadImage(url) {
    return new Promise(function (resolve, reject) {
      var Ctor = root.Image;
      if (!Ctor) { reject(fail('NO_IMAGE', 'Image is unavailable')); return; }
      var img = new Ctor();
      var settled = false;
      function ok() {
        if (settled) { return; }
        settled = true;
        if (img.decode) {
          Promise.resolve(img.decode()).then(function () { resolve(img); }, function () {
            if (img.naturalWidth || img.width) { resolve(img); }
            else { reject(fail('DECODE_FAILED', 'image decode failed: ' + url)); }
          });
        } else { resolve(img); }
      }
      img.onload = ok;
      img.onerror = function () {
        if (settled) { return; }
        settled = true;
        reject(fail('LOAD_FAILED', 'image request failed: ' + url));
      };
      img.decoding = 'async';
      img.src = String(url);
    });
  }

  function validateManifest(manifest, manifestUrl) {
    if (!manifest || typeof manifest !== 'object') {
      throw fail('BAD_MANIFEST', 'manifest must be an object');
    }
    if (manifest.renderer !== 'poses' || manifest.model3_url !== null) {
      throw fail('BAD_RENDERER', 'only the pose renderer is supported');
    }
    if (!manifest.version || !manifest.character) {
      throw fail('BAD_MANIFEST', 'version and character are required');
    }
    var poses = manifest.poses;
    if (!poses || typeof poses !== 'object') {
      throw fail('BAD_POSES', 'poses object is required');
    }
    var urls = {};
    for (var i = 0; i < POSE_KEYS.length; i++) {
      var key = POSE_KEYS[i];
      if (!poses[key]) { throw fail('BAD_POSES', 'missing pose: ' + key); }
      urls[key] = assetUrl(poses[key], manifestUrl);
    }
    return {
      preview: assetUrl(manifest.preview, manifestUrl),
      credits: manifest.credits ? assetUrl(manifest.credits, manifestUrl) : null,
      poses: urls
    };
  }

  function alphaBox(manifest, pose) {
    var meta = manifest.poseMetadata && manifest.poseMetadata[pose];
    var box = meta && meta.alphaBounds;
    if (!box || !isFinite(box.x) || !isFinite(box.y) ||
        !(box.width > 0) || !(box.height > 0)) { return null; }
    return box;
  }

  function transformedBounds(box, draw, originX, originY, scale, angle) {
    var cos = Math.cos(angle);
    var sin = Math.sin(angle);
    var pivotX = draw.width / 2;
    var pivotY = draw.height;
    var xs = [];
    var ys = [];
    [
      [box.x, box.y],
      [box.x + box.width, box.y],
      [box.x, box.y + box.height],
      [box.x + box.width, box.y + box.height]
    ].forEach(function (point) {
      var x = (point[0] - draw.x - pivotX) * scale;
      var y = (point[1] - draw.y - pivotY) * scale;
      xs.push(originX + x * cos - y * sin);
      ys.push(originY + x * sin + y * cos);
    });
    var minX = Math.min.apply(null, xs);
    var maxX = Math.max.apply(null, xs);
    var minY = Math.min.apply(null, ys);
    var maxY = Math.max.apply(null, ys);
    return { x: minX, y: minY, width: maxX - minX, height: maxY - minY };
  }

  function create(options) {
    options = options || {};
    var canvas = options.canvas;
    var width = Math.max(1, Number(options.width) || (canvas && canvas.width) || 1);
    var height = Math.max(1, Number(options.height) || (canvas && canvas.height) || 1);
    var motion = options.motion === false ? { enabled: false } :
      (options.motion && typeof options.motion === 'object' ? options.motion : { enabled: true });
    var ctx = null;
    var manifest = null;
    var safe = null;
    var loadPromise = null;
    var loadSeq = 0;
    var poseSeq = 0;
    var images = Object.create(null);
    var currentPose = options.pose || 'default';
    var ready = false;
    var error = null;
    var frames = 0;
    var speakingLevel = 0;
    var lastEmotion = null;
    var lastParams = {};
    var raf = 0;
    var paused = false;
    var destroyed = false;
    var lastBounds = { x: 0, y: 0, width: width, height: height };
    var lastDraw = null;

    if (canvas && typeof canvas.getContext === 'function') {
      canvas.width = Math.round(width);
      canvas.height = Math.round(height);
      ctx = canvas.getContext('2d');
    }
    if (!ctx) { error = 'canvas 2d context is unavailable'; }

    function state() {
      return {
        ready: ready,
        error: error,
        engine: 'poses',
        assetVersion: manifest ? manifest.version : null,
        pose: currentPose,
        frames: frames,
        bounds: {
          x: Number(lastBounds.x.toFixed(2)),
          y: Number(lastBounds.y.toFixed(2)),
          width: Number(lastBounds.width.toFixed(2)),
          height: Number(lastBounds.height.toFixed(2))
        },
        speaking: speakingLevel > 0.001,
        continuousLipSync: false,
        paused: paused,
        emotion: lastEmotion
      };
    }

    function fitFor(img, pose) {
      var iw = img.naturalWidth || img.width || 1;
      var ih = img.naturalHeight || img.height || 1;
      var scale = Math.min(width / iw, height / ih) * 0.985;
      var dw = iw * scale;
      var dh = ih * scale;
      var x = (width - dw) / 2;
      var y = height - dh;
      var box = alphaBox(manifest, pose);
      if (box) {
        lastBounds = {
          x: x + box.x * scale,
          y: y + box.y * scale,
          width: box.width * scale,
          height: box.height * scale
        };
      } else {
        lastBounds = { x: x, y: y, width: dw, height: dh };
      }
      return { x: x, y: y, width: dw, height: dh, scale: scale };
    }

    function drawAt(t, mouthOverride) {
      if (!ctx || !images[currentPose] || !manifest) { return false; }
      var img = images[currentPose];
      var draw = fitFor(img, currentPose);
      var alphaBounds = lastBounds;
      var tsec = isFinite(Number(t)) ? Math.max(0, Number(t)) : 0;
      var moving = motion.enabled !== false;
      var swayX = moving ? Math.sin(tsec * 0.53) * width * 0.006 : 0;
      var swayY = moving ? Math.sin(tsec * 1.15 + 0.4) * height * 0.003 : 0;
      var breathe = moving ? Math.sin(tsec * 1.15) * 0.0035 : 0;
      var tilt = moving ? Math.sin(tsec * 0.37) * 0.004 : 0;
      var mouth = mouthOverride == null ? speakingLevel : clamp(mouthOverride, 0, 1);
      var talkLift = mouth > 0.01 ? mouth * height * 0.0015 : 0;
      var cx = draw.x + draw.width / 2;
      var by = draw.y + draw.height;
      var drawScale = 1 + breathe;
      var originX = cx + swayX;
      var originY = by + swayY - talkLift;

      ctx.clearRect(0, 0, width, height);
      ctx.save();
      ctx.translate(originX, originY);
      ctx.rotate(tilt);
      ctx.scale(drawScale, drawScale);
      ctx.drawImage(img, -draw.width / 2, -draw.height, draw.width, draw.height);
      ctx.restore();

      lastBounds = transformedBounds(
        alphaBounds, draw, originX, originY, drawScale, tilt
      );
      lastDraw = draw;
      frames++;
      return true;
    }

    function loop() {
      raf = 0;
      if (paused || destroyed || !ready) { return; }
      drawAt((root.performance && root.performance.now ? root.performance.now() : 0) / 1000, null);
      raf = root.requestAnimationFrame ? root.requestAnimationFrame(loop) : 0;
    }

    function startLoop() {
      if (options.autoRender && !paused && !destroyed && ready && !raf &&
          root.requestAnimationFrame) {
        raf = root.requestAnimationFrame(loop);
      }
    }

    function getImage(pose) {
      if (destroyed) { return Promise.reject(fail('DESTROYED', 'avatar destroyed')); }
      if (images[pose]) { return Promise.resolve(images[pose]); }
      return loadImage(safe.poses[pose]).then(function (img) {
        if (destroyed) { throw fail('DESTROYED', 'avatar destroyed'); }
        images[pose] = img;
        return img;
      });
    }

    function load() {
      if (destroyed) { return Promise.reject(fail('DESTROYED', 'avatar destroyed')); }
      if (loadPromise) { return loadPromise; }
      var token = ++loadSeq;
      if (error && !ctx) { return Promise.reject(fail('NO_CANVAS', error)); }
      loadPromise = (function () {
        var manifestUrl = new URL(
          options.manifestUrl || './character/manifest.json',
          (root.document && root.document.baseURI) ||
          (root.location && root.location.href) || 'http://localhost/'
        );
        assertSameOrigin(manifestUrl);
        if (!root.fetch) { throw fail('NO_FETCH', 'fetch is unavailable'); }
        return root.fetch(manifestUrl, { credentials: 'same-origin' }).then(function (res) {
          if (!res.ok) { throw fail('MANIFEST_HTTP', 'manifest HTTP ' + res.status); }
          return res.json();
        }).then(function (data) {
          if (token !== loadSeq) { throw fail('STALE', 'load superseded'); }
          manifest = data;
          safe = validateManifest(data, manifestUrl);
          if (!data.poses[currentPose]) {
            throw fail('BAD_POSES', 'initial pose is unavailable: ' + currentPose);
          }
          var wanted = [currentPose];
          (options.preloadPoses || []).forEach(function (name) {
            if (data.poses[name] && wanted.indexOf(name) < 0) { wanted.push(name); }
          });
          return Promise.all(wanted.map(getImage));
        }).then(function () {
          if (token !== loadSeq || destroyed) { throw fail('STALE', 'load cancelled'); }
          ready = true;
          error = null;
          drawAt(0, 0);
          startLoop();
          return state();
        }).catch(function (err) {
          if (token === loadSeq && !destroyed) {
            ready = false;
            error = err && err.message ? err.message : String(err);
          }
          throw err;
        });
      })();
      return loadPromise;
    }

    function setPose(name) {
      if (destroyed) { return Promise.reject(fail('DESTROYED', 'avatar destroyed')); }
      if (!manifest || !safe) { return Promise.reject(fail('NOT_READY', 'load() first')); }
      if (typeof name !== 'string' || !manifest.poses[name]) {
        return Promise.reject(fail('UNKNOWN_POSE', 'unknown pose: ' + name));
      }
      if (name === currentPose && images[name]) { return Promise.resolve(state()); }
      var token = ++poseSeq;
      return getImage(name).then(function () {
        if (destroyed) { throw fail('DESTROYED', 'avatar destroyed'); }
        if (token !== poseSeq) { return state(); }
        currentPose = name;
        error = null;
        drawAt(
          root.performance && root.performance.now ? root.performance.now() / 1000 : 0,
          null
        );
        return state();
      }).catch(function (err) {
        if (!destroyed) {
          error = err && err.message ? err.message : String(err);
        }
        throw err;
      });
    }

    function setEmotion(label, intensity, params) {
      lastEmotion = {
        label: label == null ? '' : String(label),
        intensity: clamp(intensity == null ? 1 : intensity, 0, 1)
      };
      lastParams = params && typeof params === 'object' ? params : {};
      var target = EMOTIONS[lastEmotion.label] || null;
      if (!target || lastEmotion.intensity < 0.2) { return Promise.resolve(state()); }
      return setPose(target);
    }

    function setSpeaking(level) {
      speakingLevel = clamp(level, 0, 1);
      return state();
    }

    function renderFrame(t, mouth, context) {
      if (!ready || destroyed) { return false; }
      var original = ctx;
      if (context && typeof context.drawImage === 'function') {
        ctx = context;
      }
      var ok = drawAt(t, mouth);
      ctx = original;
      return ok;
    }

    function pause(value) {
      paused = !!value;
      if (paused && raf && root.cancelAnimationFrame) {
        root.cancelAnimationFrame(raf);
        raf = 0;
      }
      if (!paused) { startLoop(); }
      return state();
    }

    function destroy() {
      destroyed = true;
      loadSeq++;
      poseSeq++;
      if (raf && root.cancelAnimationFrame) { root.cancelAnimationFrame(raf); }
      raf = 0;
      ready = false;
      for (var key in images) {
        if (Object.prototype.hasOwnProperty.call(images, key)) {
          try { images[key].src = ''; } catch (e) {}
        }
      }
      images = Object.create(null);
      if (ctx) { ctx.clearRect(0, 0, width, height); }
    }

    return {
      load: load,
      setPose: setPose,
      setEmotion: setEmotion,
      setSpeaking: setSpeaking,
      renderFrame: renderFrame,
      pause: pause,
      destroy: destroy,
      getState: state
    };
  }

  return { create: create, poses: POSE_KEYS.slice() };
});
