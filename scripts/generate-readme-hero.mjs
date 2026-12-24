/**
 * node scripts/generate-readme-hero.mjs        Render the README banner and still
 * node scripts/generate-readme-hero.mjs 0 2.4  Preview individual times in seconds
 *
 * The standalone ServerKit.mp4, ServerKit.gif and previews go in tmp/sk-hero/.
 * Requires the frontend's Playwright install, Chromium with WebGL 2 and FFmpeg
 * with libx264 and libwebp_anim. Set CHROME_PATH to select a Chromium executable.
 */
import { spawn, execFileSync } from 'node:child_process';
import { once } from 'node:events';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const { chromium } = createRequire(join(root, 'frontend/package.json'))('playwright');
const work = join(root, 'tmp/sk-hero');
const banner = join(root, 'docs/screenshots/serverkit-hero');
const movie = join(work, 'ServerKit.mp4');
const duration = 12, fps = 60;
const previews = process.argv.slice(2).map(Number);
if (previews.some(t => !(t >= 0 && t < duration))) throw Error('Preview times must be in [0, 12).');
const font = name => 'url(data:font/woff2;base64,' +
    readFileSync(join(root, 'frontend/public/fonts/ibm-plex-' + name + '.woff2')).toString('base64') + ')';
mkdirSync(work, { recursive: true });
const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH,
    channel: !process.env.CHROME_PATH && !existsSync(chromium.executablePath()) ? 'chrome' : undefined,
    args: ['--enable-unsafe-swiftshader'],
});
try {
    const page = await browser.newPage();
    await page.evaluate(setup, { duration, fps, bold: font('sans-700'), medium: font('sans-500'), mono: font('mono-500') });
    const render = async t => Buffer.from((await page.evaluate(s => window.frame(s), t)).split(',')[1], 'base64');
    if (previews.length) {
        for (const t of previews) writeFileSync(join(work, 'at-' + t + '.png'), await render(t));
    } else {
        const enc = spawn('ffmpeg', ['-v', 'error', '-y', '-f', 'image2pipe', '-framerate', String(fps),
            '-i', '-', '-c:v', 'libx264', '-crf', '15', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', movie],
        { stdio: ['pipe', 'ignore', 'inherit'] });
        const finished = once(enc, 'close');
        try {
            for (let i = 0; i < duration * fps; i++) {
                const frame = await render(i / fps);
                if (!i) {
                    execFileSync('ffmpeg', ['-v', 'error', '-y', '-i', '-', '-filter_complex',
                        'scale=1280:672:flags=lanczos,split[a][b];[a]palettegen=reserve_transparent=0[p];' +
                        '[b][p]paletteuse=dither=none', '-compression_level', '9', banner + '.png'],
                    { input: frame });
                }
                if (!enc.stdin.write(frame)) await once(enc.stdin, 'drain');
                if (i % fps === 0) console.log('Rendered second', i / fps);
            }
        } finally {
            enc.stdin.end();
        }
        if ((await finished)[0]) throw Error('MP4 encoding failed');
        // Keep the first frame aligned with the still by sampling every second
        // (WebP) or fourth (GIF) frame of the 60 fps export.
        const input = ['-v', 'error', '-y', '-i', movie];
        execFileSync('ffmpeg', [...input, '-vf', 'select=not(mod(n\\,2)),scale=800:420:flags=lanczos',
            '-r', '30', '-c:v', 'libwebp_anim', '-quality', '75', '-compression_level', '4',
            '-loop', '0', banner + '.webp']);
        execFileSync('ffmpeg', [...input, '-filter_complex',
            'select=not(mod(n\\,4)),scale=640:336:flags=area,split[a][b];' +
            '[a]palettegen=max_colors=80[p];[b][p]paletteuse=dither=none',
            '-r', '15', '-loop', '0', join(work, 'ServerKit.gif')]);
    }
} finally {
    await browser.close();
}

// World units are half-resolution pixels. Every shot is a function of the same
// clock, so individual frames and motion-blur samples can be rendered out of order.
async function setup({ duration, fps, bold, medium, mono }) {
    document.fonts.add(await new FontFace('Plex', bold).load());
    document.fonts.add(await new FontFace('Medium', medium).load());
    document.fonts.add(await new FontFace('Mono', mono).load());
    const { sin, cos, PI, min, max, abs, exp, pow } = Math;
    const W = 960, H = 504, cx = W / 2, cy = H / 2;
    const tau = PI * 2;
    const mix = (a, b, p) => a + (b - a) * p;
    const ramp = (a, b, t) => min(1, max(0, (t - a) / (b - a)));
    const ease = (a, b, t) => {
        const p = ramp(a, b, t);
        return p * p * (3 - 2 * p);
    };
    const out = p => 1 - (1 - p) ** 4;
    let seed = 127;
    const random = () => (seed = seed * 16807 % 2147483647) / 2147483647;
    const particles = Array.from({ length: 200 }, () => [random(), random(), random(), random()]);
    const white = '#f5f7ff', green = '#3ddc97', blue = '#8996ff', night = '#070910';
    function canvas(w = W, h = H, scale = 2) {
        const el = document.createElement('canvas');
        el.width = w * scale;
        el.height = h * scale;
        const c = el.getContext('2d');
        c.scale(scale, scale);
        return c;
    }
    const g = canvas(), film = canvas();
    function grad(paint, ...colors) {
        colors.forEach((color, i) => paint.addColorStop(i / (colors.length - 1), color));
        return paint;
    }
    function box(c, x, y, w, h, r, fill) {
        c.beginPath();
        c.roundRect(x, y, w, h, r);
        c.fillStyle = fill;
        c.fill();
    }
    function glow(c, x, y, r, rgb) {
        c.fillStyle = grad(c.createRadialGradient(x, y, 0, x, y, r), rgb, rgb.slice(0, 7) + '00');
        c.fillRect(x - r, y - r, r * 2, r * 2);
    }
    function text(c, str, x, y, size, color = white, tracking = -size * .055, face = 'Plex') {
        c.font = size + 'px ' + face;
        c.letterSpacing = tracking + 'px';
        c.textAlign = 'center';
        c.fillStyle = color;
        c.fillText(str, x, y);
    }
    function lamp(c, x, y, r, color, power) {
        box(c, x - r, y - r, r * 2, r * 2, r, color);
        c.save();
        c.globalCompositeOperation = 'lighter';
        c.globalAlpha *= power;
        glow(c, x, y, r * 6, color + '48');
        glow(c, x, y, r * 2.5, color + 'aa');
        c.restore();
    }

    // Trace the same two rounded server bays and status lamps as favicon.svg.
    function mark(c, x, y, size, pulse, tile) {
        c.save();
        c.translate(x, y);
        c.scale(size / 32, size / 32);
        c.globalAlpha *= tile;
        box(c, 0, 0, 32, 32, 7, grad(c.createLinearGradient(0, 0, 32, 32), '#8993ff', '#6371ff', '#4652da'));
        c.strokeStyle = '#cfd7ff74';
        c.lineWidth = .28;
        c.stroke();
        c.restore();
        c.save();
        c.translate(x + size * 6 / 32, y + size * 6 / 32);
        c.scale(size / 38.4, size / 38.4);
        c.lineWidth = 2;
        c.strokeStyle = white;
        for (const v of [2, 14]) {
            c.beginPath();
            c.roundRect(2, v, 20, 8, 2);
            c.stroke();
        }
        lamp(c, 6, 6, 1, white, 0);
        lamp(c, 6, 18, 1.05, green, pulse * .66);
        box(c, 5, 17, 2, 2, 1, green);
        c.restore();
    }

    // Optical fibres carry packets along the edges of the wordmark.
    function fibres(phase) {
        g.save();
        g.globalCompositeOperation = 'lighter';
        for (const side of [-1, 1]) {
            const point = (x, k) => {
                const u = side * (x - cx) / cx;
                return cy + side * (231 + 51 * sin(3.5 * u + phase + k * .46) +
                    55 * k * cos(3 * u - phase) + 23 * sin(5 * u - phase) - u * u * 58);
            };
            for (let j = 0; j < 28; j++) {
                const k = j / 14 - 1;
                const bright = [5, 16, 20].includes(j);
                const tone = j < 18 ? '#5663ff' : '#639bff';
                g.strokeStyle = tone + (bright ? 'b0' : '3c');
                g.lineWidth = bright ? 1.2 : .7;
                g.beginPath();
                for (let x = 0; x <= W; x += 4) g.lineTo(x, point(x, k));
                g.stroke();
                const x = ((phase / tau * (4 + j % 3) + j * .618) % 1) * W;
                const y = point(x, k);
                glow(g, x, y, bright ? 36 : 12, tone + (bright ? '66' : '40'));
                lamp(g, x, y, bright ? 1.9 : 1, bright ? '#bddbff' : tone, 1);
            }
        }
        g.restore();
    }
    function title(t) {
        const phase = t * tau / duration;
        if (t < 2) t += duration;
        const slide = ease(9.86, 10.68, t);
        const size = mix(360, 126, slide);
        const x = mix(cx - 180, 124, slide), y = mix(cy - 180, 151, slide);
        const ledX = x + size * 11 / 32, ledY = y + size * 21 / 32;
        const dive = ramp(duration + .78, duration + 1.4, t);
        const zoom = exp(4.65 * dive ** 3);
        g.save();
        g.translate(mix(ledX, cx, ease(.04, .74, dive)), mix(ledY, cy, ease(.04, .74, dive)));
        g.rotate(.26 * dive ** 2);
        g.scale(zoom, zoom);
        g.translate(-ledX, -ledY);
        g.globalAlpha = ease(9.52, 9.89, t);
        g.fillStyle = night;
        g.fillRect(0, 0, W, H);
        const bg = ease(9.84, 10.74, t);
        g.globalAlpha *= bg;
        glow(g, 139, 60, 450, '#3544ad39');
        glow(g, 793, 485, 400, '#314cc43c');
        for (let i = 0; i < W; i += 18) {
            for (let j = 0; j < H; j += 18) {
                g.fillStyle = '#acb9ff25';
                g.fillRect(i + 12, j + 9, 1.1, 1.1);
            }
        }
        fibres(phase);
        // Keep the centre quiet even where the fibres cross behind the type.
        g.fillStyle = grad(g.createRadialGradient(cx, cy, 100, cx, cy, 493), night, '#070910d5', '#07091000');
        g.fillRect(0, 0, W, H);
        const reveal = out(ramp(10.18, 10.96, t));
        g.save();
        g.beginPath();
        g.rect(x + size + 6, 119, 610, 190);
        g.clip();
        g.globalAlpha *= reveal;
        text(g, 'ServerKit', 558 - 142 * (1 - reveal), 264, 140);
        g.restore();
        const tag = out(ramp(10.43, 11.18, t));
        g.globalAlpha *= tag;
        text(g, 'Deploy, manage, and monitor servers.', cx, 346 + 42 * (1 - tag), 37, '#e0e5f7', -1.15, 'Medium');
        text(g, 'OPEN SOURCE SERVER CONTROL PANEL', cx, 107 - 31 * (1 - tag), 17, '#a2adff', 3.1, 'Mono');
        g.globalAlpha = ease(9.52, 9.89, t);
        glow(g, x + size / 2, y + size / 2, size * 1.18, '#4558ff64');
        mark(g, x, y, size, .52 + .42 * cos(phase * 8) + dive * .5, ease(9.71, 10.12, t));
        g.restore();
    }

    const shots = [
        { name: 'Git', action: 'Deploy apps', time: 2.02, color: '#93a0ff', shade: '#6376ff',
            icon: 'M7 3V15M17 9C17 14 12 18 10 18M10 18a3 3 0 1 1-6 0a3 3 0 1 1 6 0M20 6a3 3 0 1 1-6 0a3 3 0 1 1 6 0' },
        { name: 'Docker', action: 'Run containers', time: 4.34, color: '#6ee1ff', shade: '#26b5fc',
            icon: 'M12 2L21 7V17L12 22L3 17V7ZM3 7L12 12L21 7M12 12V22M7.5 4.5L16.5 9.5' },
        { name: 'Metrics', action: 'Monitor CPU', time: 6.66, color: '#63f1c2', shade: '#34d799',
            icon: 'M1 12H6L10 3L14 21L18 12H23' },
    ];
    const pitch = 284, column = 864;
    const sw = 632, sh = 218;
    const metal = ['#6c7590', '#444b5f', '#313749', '#222836', '#171c29'];
    function steel(c, y, h, colors = metal) {
        return grad(c.createLinearGradient(0, y, 0, y + h), ...colors);
    }
    function vents(c, x, y, columns, rows) {
        for (let j = 0; j < rows; j++) {
            for (let i = 0; i < columns; i++) {
                const u = x + 9 * i + j % 2 * 4.5, v = y + 7 * j;
                box(c, u, v + 1.2, 6.2, 6.2, 3, '#8791aa65');
                box(c, u, v, 6.2, 6.2, 3, '#080a11');
            }
        }
    }
    // Brushed chassis, mounting ears, fasteners, perforated grilles and drive LEDs.
    function chassis(id) {
        const c = canvas(column, pitch);
        const off = id < 0, tint = off ? blue : shots[id].color;
        box(c, 0, 0, column, pitch, 0, '#040509');
        box(c, 0, 0, column, pitch - 1, 0, grad(c.createLinearGradient(0, 0, column, 0),
            '#353b4e', '#080b14', '#080b14', '#080b14', '#272c40'));
        box(c, 12, 8, 840, 268, 16, steel(c, 8, 268, ['#a6b1ce', '#252a39', '#111420']));
        box(c, 14, 11, 836, 262, 14, steel(c, 10, 266));
        for (let i = 0; i < 290; i++) {
            box(c, 20 + random() * 610, 12 + random() * 259, random() * 215, .6, 0, '#bdc3da14');
        }
        box(c, 103, 23, 658, 240, 16, steel(c, 23, 240, ['#121623', '#181b26', '#79809a']));
        box(c, 105, 25, 654, 235, 14, '#060911');
        for (const side of [0, 1]) {
            c.save();
            if (side) { c.translate(column, 0); c.scale(-1, 1); }
            box(c, 47, 12, 2, 261, 0, '#111525');
            box(c, 49, 13, 1, 258, 0, '#95a3c466');
            for (const y of [36, 248]) {
                box(c, 21, y - 10, 20, 20, 10, '#0b0d17');
                box(c, 23, y - 8, 16, 16, 8, steel(c, y - 8, 16, ['#9ca7bb', '#454c63']));
                c.save();
                c.translate(31, y);
                c.rotate(y * .35);
                box(c, -6, -1.5, 12, 3, 1.5, '#181d2f');
                c.restore();
            }
            box(c, 20, 79, 22, 126, 9, '#13161f');
            box(c, 22, 82, 18, 120, 7, grad(c.createLinearGradient(22, 82, 40, 82),
                '#353b4b', '#71788a', '#262b39', '#171b25'));
            vents(c, 58, 74, 4, 20);
            box(c, 57, 226, 37, 24, 6, '#0b0f1b');
            box(c, 62, 235, 27, 6, 3, tint);
            glow(c, 76, 238, 29, tint + '66');
            lamp(c, 76, 46, 6, side ? tint : green, 1);
            c.restore();
        }
        if (off) {
            for (let i = 0; i < 6; i++) {
                const x = 115 + i * 106;
                box(c, x, 33, 103, 218, 6, steel(c, 33, 218));
                box(c, x + 7, 41, 89, 201, 5, '#131725');
                vents(c, x + 14, 51, 8, 19);
                box(c, x + 13, 194, 76, 8, 2, '#070910');
                for (let n = 0; n < 3; n++) {
                    lamp(c, x + 24 + n * 14, 222, 3.4, n ? blue : green, 1);
                }
            }
        }
        return c;
    }
    // The two faces of each hinged display are separate surfaces.
    function face(id, reverse, progress = 0) {
        const c = canvas(sw, sh);
        const { name, action, color, shade, icon } = shots[id];
        const ink = '#080e22';
        box(c, 0, 0, sw, sh, 10, steel(c, 0, sh, reverse
            ? ['#ffffff', color, shade] : ['#919ab4', '#363e54', '#24293b']));
        box(c, 2, 2, sw - 4, sh - 4, 9, reverse
            ? grad(c.createLinearGradient(0, 0, 130, sh), color, color, shade)
            : steel(c, 0, sh, ['#2f364a', '#181e2d', '#121624']));
        c.save();
        c.clip();
        for (let i = 0; i < 18; i++) {
            c.beginPath();
            c.moveTo(-5, 121 + i * 5.5);
            c.bezierCurveTo(141, 262 + i * 5, 456, 293 - i * 3, 653, 102 + i * 7);
            c.strokeStyle = reverse ? '#08143027' : color + '25';
            c.lineWidth = 1;
            c.stroke();
        }
        c.restore();
        if (!reverse) {
            c.font = '123px Plex';
            c.letterSpacing = '-6px';
            const x = (sw - c.measureText(name).width - 136) / 2;
            glow(c, x + 54, sh / 2, 166, color + '1c');
            c.save();
            c.translate(x, 55);
            c.scale(4.5, 4.5);
            c.strokeStyle = color;
            c.lineWidth = 2;
            c.lineCap = c.lineJoin = 'round';
            c.stroke(new Path2D(icon));
            c.restore();
            text(c, name, sw / 2 + 64, 150, 123, white, -6);
        } else {
            text(c, action, sw / 2, 108, id === 1 ? 77 : 90, ink);
            const p = out(progress);
            if (id === 0) {
                text(c, 'main', 182, 165, 29, ink, 0, 'Mono');
                text(c, 'shop-api', 411, 165, 29, ink, 0, 'Mono');
                box(c, 240, 153, 76, 3, 1, '#1623433d');
                box(c, 240, 153, 76 * p, 3, 1, ink);
                c.fillStyle = ink;
                c.fill(new Path2D('M307 145L321 154.5L307 164Z'));
                if (p < .94) lamp(c, 240 + 72 * p, 154, 4, ink, 0);
            } else if (id === 1) {
                text(c, 'shop-api', 224, 165, 29, ink, 0, 'Mono');
                box(c, 319, 132, 175, 45, 22, ink);
                lamp(c, 343, 154, 6, green, p * .6);
                text(c, 'Running', 413, 163, 24, white, 0, 'Mono');
            } else {
                text(c, '23.4%', 206, 169, 32, ink, 0, 'Mono');
                c.beginPath();
                for (let i = 0; i <= 194 * p; i++) {
                    const h = 8 * sin(.2 * i) + 6 * sin(.44 * i) + 9 * cos(.076 * i) + 4 * cos(.51 * i);
                    c.lineTo(293 + i, 156 + h);
                }
                c.lineWidth = 3.4;
                c.lineJoin = 'round';
                c.strokeStyle = ink;
                c.stroke();
            }
        }
        return c;
    }

    // A repeating wall behind the three physical drawers lets the camera
    // travel from a close-up to thousands of servers in a single shot.
    const screen = document.createElement('canvas');
    screen.width = 2 * W;
    screen.height = 2 * H;
    const gl = screen.getContext('webgl2', { alpha: false, antialias: true });
    if (!gl) throw Error('WebGL 2 is required for the server rack.');
    const program = gl.createProgram();
    function shader(type, src) {
        const s = gl.createShader(type);
        gl.shaderSource(s, '#version 300 es\n' + src);
        gl.compileShader(s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(s));
        gl.attachShader(program, s);
    }
    shader(gl.VERTEX_SHADER, `
        uniform vec3 origin, u, v, angles;
        uniform float eye;
        out vec2 uv, position;
        mat2 rotate(float a) {
            return mat2(cos(a), sin(a), -sin(a), cos(a));
        }
        void main() {
            uv = vec2(gl_VertexID & 1, gl_VertexID >> 1);
            vec3 p = origin + u * (uv.x - .5) + v * (uv.y - .5);
            position = p.xy;
            p.xz = rotate(angles.x) * p.xz;
            p.yz = rotate(angles.y) * p.yz;
            p.xy = rotate(angles.z) * p.xy;
            gl_Position = vec4(p.xy * vec2(1180./480., -1180./252.), 0., eye - p.z);
        }
    `);
    shader(gl.FRAGMENT_SHADER, `
        precision highp float;
        in vec2 uv, position;
        uniform sampler2D tex;
        uniform float travel, time, light, shine;
        uniform bool wall;
        out vec4 outputColor;
        float bay(vec2 p) {
            vec2 d = abs(p) - vec2(75., 18.75);
            return length(max(d, 0.)) + min(max(d.x,d.y),0.) - 18.75;
        }
        vec3 arrayColor() {
            vec2 repeatUV = (position + vec2(0.,travel)) / vec2(864.,284.) + .5;
            vec2 index = floor(repeatUV) - vec2(0., 6.);
            vec2 cell = (fract(repeatUV) - .5) * 2.;
            vec2 p = index * vec2(8.64,2.84);
            float r = length(p);
            float pulse = time - 8.24 - .0029 * r;
            float on = smoothstep(0., .29, pulse);
            float off = smoothstep(.38, .82, pulse);
            float build = smoothstep(8.77, 9.53, time);
            float noise = fract(sin(dot(index, vec2(83.21, 17.88))) * 11234.);
            float stripe = 1. - smoothstep(.78, .93, max(abs(cell.x), abs(cell.y) * 1.2));
            vec3 tint = mix(vec3(.32,.4,1.), vec3(.42,.97,1.), noise * .63);
            vec3 rack = texture(tex, repeatUV).rgb;
            float focus = 1. - smoothstep(100., 670., length(position));
            float led = smoothstep(.4,.53,cell.y) * (1. - smoothstep(.6,.74,cell.y));
            float blink = .5 + .5 * cos(floor(cell.x*8.)*7. + time*14. + index.y*6.9);
            vec3 rgb = rack * (.26 + focus * .65) * (1.-.7 * blink * led);
            rgb += on * (1.-off) * tint * (.22 + .78 * stripe);
            // At the end of the pullback one cabinet is 8.64 x 2.84 pixels.
            // Sample the favicon outline in cabinet coordinates to light the bays.
            float outline = abs(bay(vec2(p.x,abs(p.y)-56.25)));
            float dotDist = length(vec2(p.x + 56.25,abs(p.y)-56.25));
            float logo = 1. - smoothstep(8.,11.,min(outline,dotDist));
            vec3 ink = dotDist < 12. && p.y > 0. ? vec3(.18,1.,.65) : vec3(.9,.94,1.);
            vec3 diode = mix(tint, ink, build) * (.29 + stripe * .71) * (.82 + .18 * noise);
            rgb = mix(rgb, diode, logo * on);
            return mix(rgb, vec3(.027,.035,.063), build * (1.-logo));
        }
        void main() {
            if (wall) {
                outputColor = vec4(arrayColor(),1.);
            } else {
                vec3 rgb = texture(tex,uv).rgb;
                float d = max(0., 1. - 2.6 * abs(uv.x + uv.y * .32 - shine));
                rgb = rgb * light + vec3(.84,.9,1.) * (.09 * d*d + .07 * pow(d,18.));
                outputColor = vec4(rgb,1.-smoothstep(8.35,8.74,time));
            }
        }
    `);
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(program));
    gl.useProgram(program);
    const loc = Object.fromEntries(['origin', 'u', 'v', 'angles', 'eye', 'travel', 'time', 'wall', 'light', 'shine']
        .map(k => [k, gl.getUniformLocation(program, k)]));
    function texture(c, tex = gl.createTexture()) {
        gl.bindTexture(gl.TEXTURE_2D, tex);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, c.canvas);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
        gl.generateMipmap(gl.TEXTURE_2D);
        return tex;
    }
    const cabinet = texture(chassis(-1));
    const lid = canvas(column, 160);
    box(lid, 0, 0, column, 160, 0, steel(lid, 0, 160, ['#0c0f19', '#222638', '#4a536c']));
    for (let i = 0; i < 30; i++) box(lid, 85 + 23 * i, 25, 12, 91, 5, '#090d15');
    box(lid, 0, 149, column, 3, 0, '#7680ab');
    const edge = texture(lid);
    for (const [i, s] of shots.entries()) {
        s.rack = texture(chassis(i));
        s.front = texture(face(i, false));
        s.back = texture(face(i, true, 1));
    }
    function plane(tex, center, u, v, light = 1, shine = -1) {
        gl.bindTexture(gl.TEXTURE_2D, tex);
        gl.uniform3fv(loc.origin, center);
        gl.uniform3fv(loc.u, u);
        gl.uniform3fv(loc.v, v);
        gl.uniform1f(loc.light, light);
        gl.uniform1f(loc.shine, shine);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }
    function drawer(id, t, travel) {
        const s = shots[id];
        const y = id * 3 * pitch - travel;
        const age = t - s.time;
        const extend = ease(-.76, -.29, age) * (1 - ease(1.3, 1.77, age));
        const z = 158 * extend;
        const light = .46 + .54 * extend;
        const shine = mix(-.5, 1.85, ramp(-.55, 1.42, age));
        // The rear edges of the moving drawer sit flush in the wall.
        for (const side of [-1, 1]) {
            plane(edge, [0, y + side * 135, z / 2], [832, 0, 0], [0, 0, z], .82);
            plane(edge, [side * 416, y, z / 2], [0, 270, 0], [0, 0, z], .58);
        }
        plane(s.rack, [0, y, z], [column, 0, 0], [0, pitch, 0], light, shine);
        const a = ease(0, .46, age) * PI;
        const sy = sin(a), dy = cos(a), rear = dy < 0;
        const progress = ramp(.31, 1.23, age);
        if (rear && s.progress !== progress) {
            texture(face(id, true, progress), s.back);
            s.progress = progress;
        }
        const bevel = 9;
        plane(edge, [0, y + dy * sh / 2, z + sy * sh / 2], [sw, 0, 0],
            [0, sy * bevel * 2, -dy * bevel * 2], .7);
        plane(rear ? s.back : s.front, [0, y + (rear ? sy : -sy) * bevel, z + abs(dy) * bevel],
            [sw, 0, 0], [0, abs(dy) * sh, (rear ? -sy : sy) * sh],
            light * (1 - sy * .39), shine);
    }
    function rack(t) {
        const first = ease(3.35, 3.99, t), second = ease(5.67, 6.31, t);
        const travel = (first + second) * pitch * 3;
        const fly = sin(first * PI) + sin(second * PI);
        const enter = 1 - out(ramp(1.37, 1.93, t));
        const pull = ease(8.05, 9.65, t);
        const angle = (1 - ease(8.05, 9.32, t)) * (1 - first * 2 + second * 2);
        const eye = mix(1260 + 260 * fly + 1200 * enter + 25 * sin(t * 3), 1180, pull) * pow(100, pull);
        gl.uniform3f(loc.angles, (.19 + .095 * sin(t * 3)) * angle, -.09 * angle + .11 * fly,
            angle * (.047 + .023 * cos(t * 2.5)) + .25 * enter - .28 * sin(pull * PI));
        gl.uniform1f(loc.travel, travel);
        gl.uniform1f(loc.time, t);
        gl.uniform1f(loc.eye, eye);
        gl.uniform1i(loc.wall, 1);
        plane(cabinet, [0, 0, 0], [2 * eye, 0, 0], [0, 1.6 * eye, 0]);
        gl.uniform1i(loc.wall, 0);
        if (t < 8.74) {
            if (t > 8.35) {
                gl.enable(gl.BLEND);
                gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
            }
            for (let i = 0; i < 3; i++) {
                if (abs(i * pitch * 3 - travel) < eye * .6) drawer(i, t, travel);
            }
            gl.disable(gl.BLEND);
        }
        g.drawImage(screen, 0, 0, W, H);
        g.fillStyle = grad(g.createRadialGradient(cx, cy, 172, cx, cy, 551),
            '#02041200', '#02041200', '#020412a8');
        g.fillRect(0, 0, W, H);
    }
    // A small number of bright packets carry the direction of the camera
    // through the iris and past the edges of each display as it flips.
    function burst(age, color, flip = false) {
        const u = age / .63;
        if (u <= 0 || u >= 1) return;
        g.save();
        g.globalCompositeOperation = 'lighter';
        for (const [a, velocity, size, offset] of particles) {
            const p = ramp(offset * .21, 1, u);
            const r = (flip ? 205 : 32) + (150 + 496 * velocity) * (1 - (1 - p) ** 2);
            const x = cos(tau * a) * r, y = sin(tau * a) * r * .69;
            const strength = flip ? ease(142, 174, max(abs(x) * .46, abs(y))) : 1;
            if (!strength || !p) continue;
            g.save();
            g.globalAlpha = strength * (1 - p) * (.3 + .68 * velocity);
            g.translate(cx + x, cy + y);
            g.rotate(Math.atan2(y, x));
            const length = 1 + (flip ? 24 : 75) * (1 - p) ** 4 * velocity;
            g.fillStyle = size > .82 ? white : color;
            g.fillRect(-length, -size, length, size * 2 + .5);
            if (size > .82) glow(g, 0, 0, 7, color + '70');
            g.restore();
        }
        g.restore();
    }
    function draw(t) {
        if (t < 1.43) title(t);
        if (t > 1.24 && t < 1.43) {
            const radius = 12 * exp(4.1 * ramp(1.24, 1.43, t));
            g.save();
            g.beginPath();
            g.arc(cx, cy, radius, 0, tau);
            g.clip();
            rack(t);
            g.fillStyle = grad(g.createRadialGradient(cx, cy, radius * .43, cx, cy, radius),
                '#30e5ff00', '#30e5ff33', '#64ffeac4');
            g.fillRect(0, 0, W, H);
            g.restore();
        } else if (t >= 1.43 && t < 9.89) {
            rack(t);
        }
        if (t >= 9.52) title(t);
        burst(t - 1.31, '#63f4e4');
        for (const s of shots) burst(t - s.time - .23, s.color, true);
        burst(t - 9.57, blue, true);
    }
    window.frame = t => {
        const fast = [1.4, 2.25, 3.67, 4.57, 5.99, 6.89, 8.71, 9.12, 10.28]
            .some(peak => abs(t - peak) < .32);
        const samples = !fast ? 1 : (t < 1.5 || t > 8.25 && t < 9.2) ? 9 : 5;
        for (let i = 0; i < samples; i++) {
            draw(t + ((i + .5) / samples - .5) * .76 / fps);
            film.globalAlpha = 1 / (i + 1);
            film.drawImage(g.canvas, 0, 0, W, H);
        }
        return film.canvas.toDataURL();
    };
}
