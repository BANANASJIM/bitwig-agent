package dev.bitwigagent.device;

import java.io.IOException;
import java.io.InputStream;
import java.nio.BufferUnderflowException;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Map;

/**
 * The plain meta block at the start of a user .bwpreset, the one presets.search reads: entries {@code 1, key length,
 * key, kind, value} up to a zero marker. The presets Bitwig 6.1.7 wrote in the X12e probe (Grid, built-in, plug-in,
 * Sampler) all carry creator, preset_category, tags and comment there, empty when unset; the preset's name is in the
 * body.
 */
final class PresetHeader {
    private static final int HEADER_BYTES = 65536, META_WITHIN = 128;
    private static final byte INT = 0x03, STRING = 0x08, BLOB = 0x0D, STRING_LIST = 0x19;
    private static final byte[] MAGIC = "BtWg".getBytes(StandardCharsets.US_ASCII);
    private static final byte[] META = "meta".getBytes(StandardCharsets.US_ASCII);

    private PresetHeader() {}

    /**
     * The block's string values by key, or null when the file does not start as a Bitwig document, has no meta block,
     * or the block does not parse to its end marker.
     */
    static Map<String, String> read(Path file) {
        byte[] head;
        try (InputStream in = Files.newInputStream(file)) {
            head = in.readNBytes(HEADER_BYTES);
        } catch (IOException unreadable) {
            return null;
        }
        if (indexOf(head, MAGIC, 0, MAGIC.length) != 0) return null;
        int meta = indexOf(head, META, 0, META_WITHIN);
        if (meta < 0) return null;
        ByteBuffer in = ByteBuffer.wrap(head);
        in.position(meta + META.length);
        Map<String, String> values = new HashMap<>();
        try {
            for (int marker = in.getInt(); marker != 0; marker = in.getInt()) {
                if (marker != 1) return null;
                String key = text(in);
                byte kind = in.get();
                if (kind == INT) in.getInt();
                else if (kind == STRING) values.put(key, text(in));
                else if (kind == BLOB) skip(in);
                else if (kind == STRING_LIST) for (int n = in.getInt(); n > 0; n--) text(in);
                else return null;
            }
        } catch (BufferUnderflowException | IllegalArgumentException truncated) {
            return null;
        }
        return values;
    }

    /** A length-prefixed run of bytes, its length checked against what is left before anything is allocated. */
    private static int length(ByteBuffer in) {
        int n = in.getInt();
        if (n < 0 || n > in.remaining()) throw new IllegalArgumentException("length beyond the header");
        return n;
    }

    private static String text(ByteBuffer in) {
        byte[] bytes = new byte[length(in)];
        in.get(bytes);
        return new String(bytes, StandardCharsets.UTF_8);
    }

    private static void skip(ByteBuffer in) {
        int n = length(in);
        in.position(in.position() + n);
    }

    private static int indexOf(byte[] data, byte[] needle, int from, int within) {
        for (int i = from; i <= Math.min(within, data.length) - needle.length; i++) {
            int j = 0;
            while (j < needle.length && data[i + j] == needle[j]) j++;
            if (j == needle.length) return i;
        }
        return -1;
    }
}
