#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include "jpeglib.h"

static void save(const char *name, unsigned char *bytes, unsigned long length) {
    FILE *file = fopen(name, "wb");
    if (!file || fwrite(bytes, 1, length, file) != length || fclose(file)) exit(1);
}

static void write_image(struct jpeg_compress_struct *encoder, const char *name,
                        unsigned int width, unsigned int height, boolean write_tables) {
    unsigned char *bytes = NULL;
    unsigned long length = 0;
    jpeg_mem_dest(encoder, &bytes, &length);
    encoder->image_width = width;
    encoder->image_height = height;
    jpeg_start_compress(encoder, write_tables);
    JSAMPLE pixels[19 * 3];
    while (encoder->next_scanline < height) {
        for (unsigned int i = 0; i < width * 3; ++i)
            pixels[i] = (JSAMPLE)(i * 31 + encoder->next_scanline * 19);
        JSAMPROW row = pixels;
        if (jpeg_write_scanlines(encoder, &row, 1) != 1) exit(2);
    }
    jpeg_finish_compress(encoder);
    save(name, bytes, length);
    free(bytes);
}

int main(void) {
    struct jpeg_compress_struct encoder;
    struct jpeg_error_mgr error;
    encoder.err = jpeg_std_error(&error);
    jpeg_create_compress(&encoder);
    encoder.input_components = 3;
    encoder.in_color_space = JCS_RGB;
    jpeg_set_defaults(&encoder);

    write_image(&encoder, "image_a.jpg", 13, 7, TRUE);
    write_image(&encoder, "image_b.jpg", 19, 11, TRUE);

    unsigned char *bytes = NULL;
    unsigned long length = 0;
    jpeg_mem_dest(&encoder, &bytes, &length);
    jpeg_suppress_tables(&encoder, FALSE);
    jpeg_write_tables(&encoder);
    save("tables.jpg", bytes, length);
    free(bytes);
    write_image(&encoder, "abbreviated_b.jpg", 19, 11, FALSE);

    jpeg_destroy_compress(&encoder);
    return 0;
}
