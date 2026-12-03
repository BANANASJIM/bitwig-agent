import com.bitwig.base.async.xF;
import com.bitwig.flt.document.core.master.NZF;
import com.bitwig.flt.document.core.master.iXv;
import com.bitwig.flt.document.core.master.nB3;
import dev.bitwigagent.grid.GridInsertionBridge;

/** Loaded only by name after exact binary and live Class-identity checks. */
public final class BitwigAgentGridInsertion_6_1_10 extends ONm implements GridInsertionBridge {
    private final GridInsertionBridge.Callback callback;

    public BitwigAgentGridInsertion_6_1_10(GridInsertionBridge.Callback callback) {
        super(null); // Native rejection cleanup must precede outward request failure notification.
        this.callback = java.util.Objects.requireNonNull(callback);
    }
    // javac ignores ONm's obfuscated synthetic bridges; retain their exact native conversion targets.
    @Override
    public Object sxw(Object value, iXv context) {
        return super.PDZ(value, context);
    }

    @Override
    public Object oUy(Object value, iXv context) {
        return super.upb(value, context);
    }

    @Override
    public void load(Object project, String path) {
        ((nB3) project).sxw(new String[] {path}, this);
    }

    @Override
    public void sxw(NZF converted, xF completion) {
        try {
            if (callback.delivered(converted, completion)) callback.returned();
        } catch (Throwable error) {
            callback.adapterFailure(error);
        }
        // Return normally so master.cen can perform its own context pop. Never pop it here.
    }

    @Override
    public void sxw(String message) {
        try {
            callback.earlyError(message);
        } catch (Throwable error) {
            callback.adapterFailure(error);
        }
    }
}
