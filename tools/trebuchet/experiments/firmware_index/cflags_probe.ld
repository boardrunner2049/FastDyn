ENTRY(reset)
SECTIONS {
    . = 0x08004000;
    .vectors : { *(.vectors) }
    . = 0x08004100;
    .text : { *(.text) }
    . = 0x08006000;
    .probe : { *(.probe) }
}
