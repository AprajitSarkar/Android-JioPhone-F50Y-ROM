/*
 * F50Y SurfaceFlinger VirtualDisplay GPU FBO/Blit Hook (CM13 / Android 6.0.1)
 *
 * Keeps Primary Display (mType == 0) on native RGB_565 (cfg=0x1, ctx565) with zero
 * overhead and zero stripes on the gc9305 panel, while routing VirtualDisplays
 * (scrcpy, screenrecord, mType != 0) through an offscreen RGBA_8888 FBO on the
 * primary ctx565 sharegroup (preventing GLConsumer::doGLFenceWait & VAO errors)
 * and blitting the rendered RGBA_8888 frame to mEGLSurface via a shared ctx8888
 * before eglSwapBuffers so OMX.qcom.video.encoder.avc encodes natively.
 */

#include <stdint.h>

typedef unsigned int GLuint;
typedef int GLint;
typedef int GLsizei;
typedef unsigned int GLenum;
typedef unsigned char GLboolean;
typedef char GLchar;
typedef float GLfloat;
typedef int EGLint;
typedef unsigned int EGLBoolean;
typedef void* EGLDisplay;
typedef void* EGLConfig;
typedef void* EGLSurface;
typedef void* EGLContext;

#define EGL_FALSE 0
#define EGL_TRUE 1
#define EGL_NONE 0x3038
#define EGL_WIDTH 0x3057
#define EGL_HEIGHT 0x3056
#define EGL_RED_SIZE 0x3024
#define EGL_GREEN_SIZE 0x3023
#define EGL_BLUE_SIZE 0x3022
#define EGL_SURFACE_TYPE 0x3033
#define EGL_PBUFFER_BIT 0x0001
#define EGL_RENDERABLE_TYPE 0x3040
#define EGL_OPENGL_ES2_BIT 0x0004
#define EGL_CONTEXT_CLIENT_VERSION 0x3098

#define GL_FALSE 0
#define GL_TEXTURE_2D 0x0DE1
#define GL_RGBA 0x1908
#define GL_UNSIGNED_BYTE 0x1401
#define GL_FLOAT 0x1406
#define GL_NEAREST 0x2600
#define GL_CLAMP_TO_EDGE 0x812F
#define GL_TEXTURE_MIN_FILTER 0x2801
#define GL_TEXTURE_MAG_FILTER 0x2800
#define GL_TEXTURE_WRAP_S 0x2802
#define GL_TEXTURE_WRAP_T 0x2803
#define GL_FRAMEBUFFER 0x8D40
#define GL_COLOR_ATTACHMENT0 0x8CE0
#define GL_FRAGMENT_SHADER 0x8B30
#define GL_VERTEX_SHADER 0x8B31
#define GL_TEXTURE0 0x84C0
#define GL_BLEND 0x0BE2
#define GL_SCISSOR_TEST 0x0C11
#define GL_DEPTH_TEST 0x0B71
#define GL_CULL_FACE 0x0B44
#define GL_TRIANGLE_STRIP 0x0005

static inline uintptr_t get_sf_load_bias(void) {
    uintptr_t here, link_va;
    __asm__ volatile(
        "adr %0, 1f\n"
        "ldr %1, 2f\n"
        "b 3f\n"
        ".align 2\n"
        "2: .word 1f\n"
        "1:\n"
        "3:\n"
        : "=r"(here), "=r"(link_va)
    );
    return here - link_va;
}

typedef struct {
    EGLDisplay dpy;
    EGLContext ctx565;
    EGLContext ctx8888;
    EGLConfig  cfg565;
    EGLSurface pbuf565;
    GLuint     fbo8888;
    GLuint     tex8888;
    int        w;
    int        h;
    GLuint     prog;
    GLint      uTex;
} SfHookState;

#define STATE_VA 0x47000u
#define FN(va, sig) ((sig)(bias + (va)))

/* CM13 libsurfaceflinger.so exact PLT VAs (relative to ELF VA 0x0) */
#define fn_eglChooseConfig        FN(0x10608u, EGLBoolean(*)(EGLDisplay, const EGLint*, EGLConfig*, EGLint, EGLint*))
#define fn_eglCreateContext       FN(0x10554u, EGLContext(*)(EGLDisplay, EGLConfig, EGLContext, const EGLint*))
#define fn_eglCreatePbufferSurf   FN(0x10560u, EGLSurface(*)(EGLDisplay, EGLConfig, const EGLint*))
#define fn_eglMakeCurrent         FN(0x0f87cu, EGLBoolean(*)(EGLDisplay, EGLSurface, EGLSurface, EGLContext))
#define fn_eglSwapBuffers         FN(0x0f84cu, EGLBoolean(*)(EGLDisplay, EGLSurface))
#define fn_glGenTextures          FN(0x105d8u, void(*)(GLsizei, GLuint*))
#define fn_glBindTexture          FN(0x0fdc8u, void(*)(GLenum, GLuint))
#define fn_glTexImage2D           FN(0x0fdd4u, void(*)(GLenum, GLint, GLint, GLsizei, GLsizei, GLint, GLenum, GLenum, const void*))
#define fn_glTexParameteri        FN(0x10788u, void(*)(GLenum, GLenum, GLint))
#define fn_glGenFramebuffers      FN(0x0fdbcu, void(*)(GLsizei, GLuint*))
#define fn_glBindFramebuffer      FN(0x0fda4u, void(*)(GLenum, GLuint))
#define fn_glFramebufferTexture2D FN(0x0fdb0u, void(*)(GLenum, GLenum, GLenum, GLuint, GLint))
#define fn_glFlush                FN(0x105a8u, void(*)(void))
#define fn_glViewport             FN(0x10668u, void(*)(GLint, GLint, GLsizei, GLsizei))
#define fn_glDisable              FN(0x0fd80u, void(*)(GLenum))
#define fn_glCreateShader         FN(0x104b8u, GLuint(*)(GLenum))
#define fn_glShaderSource         FN(0x104c4u, void(*)(GLuint, GLsizei, const GLchar**, const GLint*))
#define fn_glCompileShader        FN(0x104d0u, void(*)(GLuint))
#define fn_glCreateProgram        FN(0x1041cu, GLuint(*)(void))
#define fn_glAttachShader         FN(0x10428u, void(*)(GLuint, GLuint))
#define fn_glLinkProgram          FN(0x10440u, void(*)(GLuint))
#define fn_glUseProgram           FN(0x10464u, void(*)(GLuint))
#define fn_glBindAttribLocation   FN(0x10434u, void(*)(GLuint, GLuint, const GLchar*))
#define fn_glGetUniformLocation   FN(0x10458u, GLint(*)(GLuint, const GLchar*))
#define fn_glUniform1i            FN(0x104f4u, void(*)(GLint, GLint))
#define fn_glActiveTexture        FN(0x10800u, void(*)(GLenum))
#define fn_glEnableVertexAttrib   FN(0x1047cu, void(*)(GLuint))
#define fn_glVertexAttribPtr      FN(0x107e8u, void(*)(GLuint, GLint, GLenum, GLboolean, GLsizei, const void*))
#define fn_glDrawArrays           FN(0x10770u, void(*)(GLenum, GLint, GLsizei))

static EGLConfig get_cfg565(uintptr_t bias, EGLDisplay dpy) {
    const EGLint attr[] = {
        EGL_SURFACE_TYPE, EGL_PBUFFER_BIT,
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
        EGL_RED_SIZE, 5,
        EGL_GREEN_SIZE, 6,
        EGL_BLUE_SIZE, 5,
        EGL_NONE
    };
    EGLConfig cfg = 0;
    EGLint n = 0;
    fn_eglChooseConfig(dpy, attr, &cfg, 1, &n);
    return cfg;
}

__attribute__((section(".entry"), used))
EGLBoolean sf_make_current_hook(uint8_t* dev, EGLDisplay dpy, EGLContext ctx565) {
    uintptr_t bias = get_sf_load_bias();
    SfHookState* st = (SfHookState*)(bias + STATE_VA);
    uint32_t mType = *(uint32_t*)(dev + 0x48);
    if (mType == 0) {
        EGLSurface surf = *(EGLSurface*)(dev + 0x68);
        return fn_eglMakeCurrent(dpy, surf, surf, ctx565);
    }
    st->dpy = dpy;
    st->ctx565 = ctx565;
    if (!st->pbuf565) {
        if (!st->cfg565) st->cfg565 = get_cfg565(bias, dpy);
        const EGLint pb[] = { EGL_WIDTH, 16, EGL_HEIGHT, 16, EGL_NONE };
        st->pbuf565 = fn_eglCreatePbufferSurf(dpy, st->cfg565, pb);
    }
    if (!fn_eglMakeCurrent(dpy, st->pbuf565, st->pbuf565, ctx565)) {
        return EGL_FALSE;
    }
    int w = *(int*)(dev + 0x6c);
    int h = *(int*)(dev + 0x70);
    if (!st->tex8888) {
        fn_glGenTextures(1, &st->tex8888);
        fn_glGenFramebuffers(1, &st->fbo8888);
    }
    if (w != st->w || h != st->h) {
        fn_glBindTexture(GL_TEXTURE_2D, st->tex8888);
        fn_glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, w, h, 0, GL_RGBA, GL_UNSIGNED_BYTE, 0);
        fn_glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
        fn_glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
        fn_glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
        fn_glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
        fn_glBindFramebuffer(GL_FRAMEBUFFER, st->fbo8888);
        fn_glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, st->tex8888, 0);
        st->w = w;
        st->h = h;
    } else {
        fn_glBindFramebuffer(GL_FRAMEBUFFER, st->fbo8888);
    }
    return EGL_TRUE;
}

__attribute__((section(".entry"), used))
EGLBoolean sf_swap_buffers_hook(uint8_t* dev) {
    uintptr_t bias = get_sf_load_bias();
    SfHookState* st = (SfHookState*)(bias + STATE_VA);
    uint32_t mType = *(uint32_t*)(dev + 0x48);
    EGLDisplay dpy = *(EGLDisplay*)(dev + 0x64);
    EGLSurface vSurf = *(EGLSurface*)(dev + 0x68);
    if (mType == 0) {
        return fn_eglSwapBuffers(dpy, vSurf);
    }
    fn_glBindFramebuffer(GL_FRAMEBUFFER, 0);
    fn_glFlush();

    if (!st->ctx8888) {
        EGLConfig cfg8888 = *(EGLConfig*)(dev + 0x60);
        const EGLint ca[] = { EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE };
        st->ctx8888 = fn_eglCreateContext(dpy, cfg8888, st->ctx565, ca);
    }
    if (!st->ctx8888 || !fn_eglMakeCurrent(dpy, vSurf, vSurf, st->ctx8888)) {
        if (st->pbuf565) fn_eglMakeCurrent(dpy, st->pbuf565, st->pbuf565, st->ctx565);
        return EGL_FALSE;
    }
    if (!st->prog) {
        const GLchar* vsrc = "attribute vec2 aPos; varying vec2 vUv; void main(){ vUv = aPos * 0.5 + 0.5; gl_Position = vec4(aPos, 0.0, 1.0); }";
        const GLchar* fsrc = "precision mediump float; varying vec2 vUv; uniform sampler2D uTex; void main(){ gl_FragColor = texture2D(uTex, vUv); }";
        GLuint vs = fn_glCreateShader(GL_VERTEX_SHADER);
        fn_glShaderSource(vs, 1, &vsrc, 0);
        fn_glCompileShader(vs);
        GLuint fs = fn_glCreateShader(GL_FRAGMENT_SHADER);
        fn_glShaderSource(fs, 1, &fsrc, 0);
        fn_glCompileShader(fs);
        GLuint p = fn_glCreateProgram();
        fn_glAttachShader(p, vs);
        fn_glAttachShader(p, fs);
        const GLchar* attrName = "aPos";
        fn_glBindAttribLocation(p, 0, attrName);
        fn_glLinkProgram(p);
        const GLchar* uniName = "uTex";
        st->uTex = fn_glGetUniformLocation(p, uniName);
        st->prog = p;
    }
    int w = *(int*)(dev + 0x6c);
    int h = *(int*)(dev + 0x70);
    fn_glViewport(0, 0, w, h);
    fn_glDisable(GL_BLEND);
    fn_glDisable(GL_SCISSOR_TEST);
    fn_glDisable(GL_DEPTH_TEST);
    fn_glDisable(GL_CULL_FACE);
    fn_glUseProgram(st->prog);
    fn_glActiveTexture(GL_TEXTURE0);
    fn_glBindTexture(GL_TEXTURE_2D, st->tex8888);
    fn_glUniform1i(st->uTex, 0);
    const GLfloat quad[8] = { -1.0f, -1.0f, 1.0f, -1.0f, -1.0f, 1.0f, 1.0f, 1.0f };
    fn_glEnableVertexAttrib(0);
    fn_glVertexAttribPtr(0, 2, GL_FLOAT, GL_FALSE, 0, quad);
    fn_glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);

    EGLBoolean ok = fn_eglSwapBuffers(dpy, vSurf);
    fn_eglMakeCurrent(dpy, st->pbuf565, st->pbuf565, st->ctx565);
    return ok;
}
