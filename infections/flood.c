/* Reference C infection: flood. Infect every linked node once.
 *
 * The node writes text lines to stdin:   infected / peer <name> ... / go
 * This program answers on stdout:        infect <name>
 * It must not open sockets or files. The node does all the sending.
 */
#include <stdio.h>
#include <string.h>

int main(void) {
    char line[256];
    while (fgets(line, sizeof line, stdin) != NULL) {
        line[strcspn(line, "\r\n")] = '\0';
        if (strncmp(line, "peer ", 5) == 0 && line[5] != '\0') {
            printf("infect %s\n", line + 5);
            fflush(stdout);
        }
    }
    return 0;
}
