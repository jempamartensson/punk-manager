# punk-serve: Punk-Manager's render server (ARCHITECTURE.md 4.1).
#
# Built against a Houdini install's USD, the same one HdPunkRay is built
# against, so the delegate plugin loads as it is:
#   cmake -G Ninja -S serve -B build/serve -DHFS=/opt/hfs22.0.508
#   ninja -C build/serve
cmake_minimum_required(VERSION 3.16)
project(punk_serve CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

set(HFS "/opt/hfs22.0.508" CACHE PATH "Houdini install")
if(NOT EXISTS ${HFS}/toolkit/include/pxr/pxr.h)
  message(FATAL_ERROR "No USD headers under ${HFS}/toolkit/include: set -DHFS=<Houdini install>")
endif()

add_executable(punk-serve punk_serve.cpp)
target_include_directories(punk-serve SYSTEM PRIVATE
  ${HFS}/toolkit/include ${HFS}/python/include/python3.13)
target_compile_definitions(punk-serve PRIVATE TBB_SUPPRESS_DEPRECATED_MESSAGES=1)
target_compile_options(punk-serve PRIVATE -Wall -Wno-deprecated -Wno-deprecated-declarations)
foreach(l usdImaging usdGeom usd hd hf cameraUtil sdf ar plug trace work vt gf tf arch js python)
  target_link_libraries(punk-serve PRIVATE ${HFS}/dsolib/libpxr_${l}.so)
endforeach()
target_link_libraries(punk-serve PRIVATE ${HFS}/dsolib/libtbb.so
  ${HFS}/python/lib/libpython3.13.so rt pthread)
set_target_properties(punk-serve PROPERTIES
  BUILD_RPATH "${HFS}/dsolib;${HFS}/python/lib"
  INSTALL_RPATH "${HFS}/dsolib;${HFS}/python/lib")
