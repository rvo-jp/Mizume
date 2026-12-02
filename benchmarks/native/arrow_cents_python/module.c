#include <Python.h>

#include <stdint.h>
#include <string.h>
#include <arrow/c/abi.h>

#include "cents.h"
#include "cents_layout.h"

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error The native numeric ABI requires little-endian buffers.
#endif

struct Column {
    PyObject *capsules;
    struct ArrowSchema schema;
    struct ArrowArray array;
};

struct Span {
    const uint8_t *values;
    size_t bytes;
    const uint8_t *validity;
    size_t bitmap_bytes;
    size_t origin;
};

static int take_column(PyObject *producer, struct Column *out) {
    PyObject *pair = PyObject_CallMethod(producer, "__arrow_c_array__", NULL);
    if (!pair) return 0;
    out->capsules = pair;
    if (!PyTuple_Check(pair) || PyTuple_Size(pair) != 2) {
        PyErr_SetString(PyExc_TypeError, "expected an Arrow schema and array capsule pair");
        return 0;
    }
    struct ArrowSchema *schema = PyCapsule_GetPointer(PyTuple_GetItem(pair, 0), "arrow_schema");
    if (!schema) return 0;
    struct ArrowArray *array = PyCapsule_GetPointer(PyTuple_GetItem(pair, 1), "arrow_array");
    if (!array) return 0;
    if (!schema->release || !array->release) {
        PyErr_SetString(PyExc_ValueError, "the Arrow capsules have already been consumed");
        return 0;
    }
    out->schema = *schema;
    out->array = *array;
    schema->release = NULL;
    array->release = NULL;
    return 1;
}

static void release_column(struct Column *column) {
    if (column->array.release) column->array.release(&column->array);
    if (column->schema.release) column->schema.release(&column->schema);
    Py_XDECREF(column->capsules);
}

static int span(const struct Column *column, const char *format, size_t width, struct Span *out) {
    const struct ArrowSchema *schema = &column->schema;
    const struct ArrowArray *array = &column->array;
    if (!schema->format || strcmp(schema->format, format) || schema->n_children || schema->metadata ||
            schema->dictionary || array->n_children || array->dictionary) {
        PyErr_SetString(PyExc_TypeError, "expected primitive Arrow int32 zones and float64 amounts");
        return 0;
    }
    if (array->length < 0 || array->length > MZ_MAX_BATCH || array->offset < 0 ||
            array->null_count < -1 || array->null_count > array->length ||
            array->n_buffers != 2 || !array->buffers) {
        PyErr_SetString(PyExc_ValueError, "invalid Arrow array shape");
        return 0;
    }
    const size_t rows = (size_t)array->length;
    const size_t offset = (size_t)array->offset;
    if (!rows) return 1;
    const uint8_t *values = array->buffers[1];
    const uint8_t *validity = array->buffers[0];
    if (offset > (size_t)PTRDIFF_MAX / width - rows ||
            !values || (offset + rows) * width > UINTPTR_MAX - (uintptr_t)values ||
            (!validity && array->null_count != 0)) {
        PyErr_SetString(PyExc_ValueError, "invalid Arrow buffer window");
        return 0;
    }
    out->values = values + offset * width;
    out->bytes = rows * width;
    if (validity) {
        const size_t skip = offset / 8;
        const size_t bits = offset % 8;
        const size_t needed = (bits + rows + 7) / 8;
        if (skip + needed > UINTPTR_MAX - (uintptr_t)validity) {
            PyErr_SetString(PyExc_ValueError, "invalid Arrow validity window");
            return 0;
        }
        out->validity = validity + skip;
        out->bitmap_bytes = needed;
        out->origin = bits;
    }
    return 1;
}

static int append(PyObject *pair, const uint8_t *old, uint8_t *next, uint64_t *total) {
    PyObject *zones;
    PyObject *amounts;
    if (!PyTuple_Check(pair)) {
        PyErr_SetString(PyExc_TypeError, "each batch must contain two Arrow columns in a tuple");
        return 0;
    }
    if (!PyArg_ParseTuple(pair, "OO:aggregate batch", &zones, &amounts)) return 0;
    struct Column zone = {0}, amount = {0};
    struct Span a = {0}, b = {0};
    int accepted = 0;
    PyObject *type, *value, *traceback;
    if (!take_column(zones, &zone) || !take_column(amounts, &amount)) goto done;
    if (!span(&zone, "i", 4, &a) || !span(&amount, "g", 8, &b)) goto done;
    if (zone.array.length != amount.array.length) {
        PyErr_SetString(PyExc_ValueError, "Arrow columns have different row counts");
        goto done;
    }
    uint64_t rows = (uint64_t)zone.array.length;
    if (rows > INT64_MAX - *total) {
        PyErr_SetString(PyExc_OverflowError, "row count exceeds signed64");
        goto done;
    }
    const int status = parquet_total_cents_batch(
        a.values, a.bytes, a.validity, a.bitmap_bytes, a.origin,
        b.values, b.bytes, b.validity, b.bitmap_bytes, b.origin,
        (size_t)rows, old, MZ_CENT_STATE_BYTES, next, MZ_CENT_STATE_BYTES);
    if (status) {
        PyErr_Format(PyExc_ValueError, "Mizume declined the numeric batch (%d)", status);
        goto done;
    }
    *total += rows;
    accepted = 1;
done:
    // Producer callbacks may run Python. Save the original error until all owners are released.
    PyErr_Fetch(&type, &value, &traceback);
    release_column(&amount);
    release_column(&zone);
    if (type) PyErr_Restore(type, value, traceback);
    return accepted && !PyErr_Occurred();
}

static PyObject *aggregate(PyObject *self, PyObject *batches) {
    (void)self;
    PyObject *iterator = PyObject_GetIter(batches);
    if (!iterator) return NULL;
    uint8_t first[MZ_CENT_STATE_BYTES] = {0};
    uint8_t second[MZ_CENT_STATE_BYTES];
    uint8_t *old = first, *next = second;
    uint64_t total = 0;
    PyObject *item;
    while ((item = PyIter_Next(iterator))) {
        int accepted = PyErr_CheckSignals() == 0 && append(item, old, next, &total);
        Py_DECREF(item);
        if (!accepted) {
            Py_DECREF(iterator);
            return NULL;
        }
        uint8_t *previous = old;
        old = next;
        next = previous;
    }
    Py_DECREF(iterator);
    if (PyErr_Occurred() || PyErr_CheckSignals() < 0) return NULL;
    return PyBytes_FromStringAndSize((const char *)old, MZ_CENT_STATE_BYTES);
}

static PyMethodDef methods[] = {
    {"aggregate", aggregate, METH_O, "Aggregate pairs of CPU Arrow zone and amount columns."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef module = {
    .m_base = PyModuleDef_HEAD_INIT,
    .m_name = "_mizume_arrow_cents",
    .m_size = -1,
    .m_methods = methods,
};

PyMODINIT_FUNC PyInit__mizume_arrow_cents(void) {
    PyObject *result = PyModule_Create(&module);
    if (result && PyModule_AddIntConstant(result, "MAX_BATCH", MZ_MAX_BATCH) < 0) {
        Py_DECREF(result);
        return NULL;
    }
    return result;
}
