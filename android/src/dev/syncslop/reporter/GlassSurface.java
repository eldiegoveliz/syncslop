package dev.syncslop.reporter;

import android.graphics.Bitmap;
import android.graphics.BlendMode;
import android.graphics.BlendModeColorFilter;
import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.LinearGradient;
import android.graphics.Outline;
import android.graphics.Paint;
import android.graphics.PixelFormat;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.RenderEffect;
import android.graphics.Shader;
import android.graphics.drawable.Drawable;
import android.os.Build;
import android.view.View;
import android.view.ViewOutlineProvider;
import android.widget.FrameLayout;

/**
 * Dock glass (DESIGN.md, Dock): the content behind, blurred, under a near-solid tint, with a hairline
 * edge lit from above and below. No inner highlight shape. Android 12+ blurs on the GPU with
 * RenderEffect; older versions and software renders draw the content small and scale it up.
 */
final class GlassSurface extends FrameLayout {
    static final int DARK_TINT = 0xE01C1C1C, LIGHT_TINT = 0xD9FAFBFC;
    private static final int BLUR_DP = 6;

    private final Backdrop backdrop;
    final Edge edge;

    GlassSurface(MainActivity activity) {
        super(activity);
        boolean dark = activity.appearance.dark;
        float density = getResources().getDisplayMetrics().density;
        setClipToOutline(true);
        setOutlineProvider(new ViewOutlineProvider() {
            @Override public void getOutline(View view, Outline outline) {
                outline.setRoundRect(0, 0, view.getWidth(), view.getHeight(), view.getHeight() / 2f);
            }
        });
        backdrop = new Backdrop(activity, dark ? DARK_TINT : LIGHT_TINT, Math.round(BLUR_DP * density));
        addView(backdrop, new LayoutParams(-1, -1));
        edge = new Edge(dark, density);
    }

    /** Glass is solid to touch: a tap on its empty padding never reaches the row behind it. */
    @Override public boolean onTouchEvent(android.view.MotionEvent event) {
        super.onTouchEvent(event);
        return true;
    }

    void setSource(View source, int paper) {
        backdrop.source = source;
        backdrop.paper = paper;
        backdrop.invalidate();
    }

    void refresh() { backdrop.invalidate(); }

    /** Draws the source view's pixels that sit behind this surface, blurred and tinted. */
    private static final class Backdrop extends View {
        private final int tint, blur;
        private final Paint scaled = new Paint(Paint.FILTER_BITMAP_FLAG | Paint.ANTI_ALIAS_FLAG);
        private final int[] sourceAt = new int[2], selfAt = new int[2];
        private final Rect target = new Rect();
        private final android.graphics.Path round = new android.graphics.Path();
        private Bitmap small;
        View source;
        int paper;

        Backdrop(MainActivity activity, int tint, int blur) {
            super(activity);
            this.tint = tint;
            this.blur = blur;
            setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
            if (Build.VERSION.SDK_INT >= 31) {
                setRenderEffect(RenderEffect.createColorFilterEffect(new BlendModeColorFilter(tint, BlendMode.SRC_OVER),
                        RenderEffect.createBlurEffect(blur, blur, Shader.TileMode.CLAMP)));
            }
        }

        @Override protected void onDraw(Canvas canvas) {
            if (getWidth() == 0 || getHeight() == 0) return;
            // Clip here as well as by outline: software canvases ignore outline clipping.
            round.reset();
            round.addRoundRect(0, 0, getWidth(), getHeight(), getHeight() / 2f, getHeight() / 2f, android.graphics.Path.Direction.CW);
            canvas.clipPath(round);
            if (source == null) {
                canvas.drawColor(paper);
                canvas.drawColor(tint);
                return;
            }
            source.getLocationInWindow(sourceAt);
            getLocationInWindow(selfAt);
            float dx = sourceAt[0] - selfAt[0] - source.getScrollX(), dy = sourceAt[1] - selfAt[1] - source.getScrollY();
            if (Build.VERSION.SDK_INT >= 31 && canvas.isHardwareAccelerated()) {
                // Blur and tint come from the RenderEffect set on this view.
                canvas.drawColor(paper);
                canvas.save();
                canvas.translate(dx, dy);
                source.draw(canvas);
                canvas.restore();
                return;
            }
            int step = Math.max(2, Math.round(blur * 1.5f)), width = Math.max(1, getWidth() / step + 1), height = Math.max(1, getHeight() / step + 1);
            if (small == null || small.getWidth() != width || small.getHeight() != height) {
                small = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
            }
            Canvas tiny = new Canvas(small);
            tiny.drawColor(paper);
            tiny.scale(1f / step, 1f / step);
            tiny.translate(dx, dy);
            source.draw(tiny);
            target.set(0, 0, width * step, height * step);
            canvas.drawBitmap(small, null, target, scaled);
            canvas.drawColor(tint);
        }
    }

    /** Hairline perimeter, brighter at the top and bottom like light following the curve. */
    static final class Edge extends Drawable {
        private final Paint stroke = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF line = new RectF();
        private final boolean dark;

        Edge(boolean dark, float density) {
            this.dark = dark;
            stroke.setStyle(Paint.Style.STROKE);
            stroke.setStrokeWidth(density);
        }

        @Override protected void onBoundsChange(Rect bounds) {
            float half = stroke.getStrokeWidth() / 2;
            line.set(bounds.left + half, bounds.top + half, bounds.right - half, bounds.bottom - half);
            int[] colors = dark ? new int[]{0x38ffffff, 0x08ffffff, 0x08ffffff, 0x2bffffff}
                    : new int[]{0x0f18202a, 0x1a18202a, 0x1a18202a, 0x2918202a};
            stroke.setShader(new LinearGradient(0, bounds.top, 0, bounds.bottom, colors,
                    new float[]{0, .4f, .6f, 1}, Shader.TileMode.CLAMP));
        }

        @Override public void draw(Canvas canvas) {
            float radius = line.height() / 2;
            canvas.drawRoundRect(line, radius, radius, stroke);
        }

        @Override public void setAlpha(int alpha) { }
        @Override public void setColorFilter(ColorFilter filter) { }
        @Override public int getOpacity() { return PixelFormat.TRANSLUCENT; }
    }
}
